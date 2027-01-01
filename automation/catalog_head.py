"""Bind the public catalog tip to a signed, independently discoverable release."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import urllib.error

import relay_publication
import relay_store
from catalog_read import RAW, read

from publish import CATALOG_INDEX, CATALOG_INDEX_VERSION, INDEX_MARKER, PART_BYTES, compact, sha
from registry import CAT, HEAD, REPO, SHA, SOURCE, blob, command, fetch, git, remote, require

BRANCH = "refs/heads/catalog-head"
FILE = "catalog-head.json"
KEY_ID = "gittrove-catalog-v1"
KEY_ENV = "CATALOG_HEAD_PRIVATE_KEY"
PIN = Path(__file__).with_name("catalog-head.pub")
CATALOG_ID = "96893f84-8b64-4537-aec9-70cef06f4ec2"
OWNER = 3665700
MAX_HEAD = 4096
LIFETIME = 7 * 86400
RENEW = 2 * 86400
PUBLIC_PREFIX = bytes.fromhex("302a300506032b6570032100")


def openssl(*args, data=None):
    binary = shutil.which("openssl")
    if not binary and os.name == "nt":
        binary = Path(os.environ["ProgramFiles"]) / "Git/usr/bin/openssl.exe"
    require(binary, "OpenSSL 3 required")
    return command(binary, *args, data=data, timeout=15)


def payload(commit, digest, sequence, now):
    require(re.fullmatch(SHA, commit) and re.fullmatch("[a-f0-9]{64}", digest)
            and type(sequence) is int and 0 < sequence < 2**63
            and type(now) is int and now > 0, "invalid catalog head")
    return dict(version=1, repository_id=int(SOURCE), owner_id=OWNER, catalog_id=CATALOG_ID,
                branch="catalog", commit=commit, sequence=sequence, index_sha256=digest,
                published_at=now, expires_at=now + LIFETIME, key_id=KEY_ID)


def public_key():
    raw = base64.b64decode(PIN.read_text(encoding="ascii").strip(), validate=True)
    require(len(raw) == 32, "invalid catalog public key")
    return PUBLIC_PREFIX + raw


def verify(raw):
    envelope = json.loads(raw)
    body = envelope["signed"]
    expected = payload(body["commit"], body["index_sha256"], body["sequence"], body["published_at"])
    signature = base64.b64decode(envelope["signature"], validate=True)
    require(len(signature) == 64 and raw == compact(dict(signed=expected, signature=envelope["signature"])),
            "invalid signed catalog metadata")
    with tempfile.TemporaryDirectory() as tmp:
        msg, sig = Path(tmp) / "message", Path(tmp) / "signature"
        msg.write_bytes(compact(expected))
        sig.write_bytes(signature)
        pub = Path(tmp) / "public"
        pub.write_bytes(public_key())
        openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                "-inkey", pub, "-in", msg, "-sigfile", sig)
    return expected


def sign(body, private):
    require(openssl("pkey", "-pubout", "-outform", "DER", data=private) == public_key(),
            "catalog key does not match the client pin")
    with tempfile.TemporaryDirectory() as tmp:
        msg = Path(tmp) / "message"
        msg.write_bytes(compact(body))
        # The protected Linux job passes the PEM via stdin, never via argv.
        key, data = "/dev/stdin", private
        if os.name == "nt":
            key, data = Path(tmp) / "test-key", None
            key.write_bytes(private)
        sig = openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", msg, data=data)
    raw = compact(dict(signed=body, signature=base64.b64encode(sig).decode("ascii")))
    verify(raw)
    return raw


def reservation(body, root, prior):
    return dict(body=body, root=root, parent=prior)


def verify_public(body, raw):
    """Check anonymous delivery from the fixed Registry paths, never from a relay."""
    prefix = f"{RAW}/{REPO}/"
    pinned = prefix + body["commit"] + "/"
    for delay in (0, 5, 20):
        time.sleep(delay)
        try:
            require(read(prefix + "catalog-head/" + FILE, MAX_HEAD) == raw, "public signed head stale")
            index = read(pinned + CATALOG_INDEX, PART_BYTES)
            require(sha(index) == body["index_sha256"], "public catalog root differs")
            root = json.loads(index)
            require(sha(read(pinned + "catalog.json", 8 << 20)) == root["snapshot_hash"], "public catalog differs")
            for key, path in (("relays", "relays.json"), ("icons", "icons.json"), ("stats", "stats.json"),
                              ("icons_index", "icons-index.json"), ("listings", "listings.json")):
                descriptor = root["extensions"].get(key)
                if descriptor:
                    data = read(pinned + path, PART_BYTES)
                    require(len(data) == descriptor["size"] and sha(data) == descriptor["sha256"],
                            "public extension differs")
                    if key == "icons_index":
                        relay_publication.verify_icon_parts(root, json.loads(data),
                                                            lambda name, limit: read(pinned + name, limit))
            return
        except urllib.error.HTTPError as exc:
            if exc.code != 404 and exc.code < 500:
                raise
        except (OSError, ValueError):
            pass
    raise ValueError("public catalog not confirmed; retry after propagation")


def confirm(tip, item, head, raw, public=None):
    require(verify(raw) == item["body"], "unexpected signed bytes")
    if public:
        public(item["body"], raw)
    archived = dict(item, head=head, signed=raw.decode())
    confirmed = dict(confirmed=archived)
    new_tip = relay_store.append(relay_store.ARCHIVE, tip, confirmed,
                                 f"chore: confirm signed catalog {item['body']['sequence']}")
    return new_tip, confirmed


def historical_record(prior, old, raw, commit, public=None):
    """Disambiguate lost pushes before reserving another sequence."""
    tip, record = relay_store.load(relay_store.ARCHIVE)
    confirmed = record.get("confirmed")
    pending = record.get("pending")
    if not tip:
        # Never infer a new signing history merely from a missing branch.
        anchor = prior or "initialize-" + commit
        require(os.environ.get("CATALOG_HEAD_BOOTSTRAP") == anchor, "approve the existing signed head or initialization")
        if prior:
            fetch(old["commit"], old["commit"])
            previous_index = blob(old["commit"], CATALOG_INDEX, PART_BYTES)
            require(sha(previous_index) == old["index_sha256"], "wrong bootstrap catalog")
            return confirm(tip, reservation(old, json.loads(previous_index), ""), prior, raw, public)
        return tip, record
    if pending and prior and pending["body"] == old:
        return confirm(tip, pending, prior, raw, public)
    if confirmed:
        require(verify(confirmed["signed"].encode()) == confirmed["body"]
                and sha(compact(confirmed["root"])) == confirmed["body"]["index_sha256"],
                "unverified signature archive")
        if not prior:
            require(os.environ.get("CATALOG_HEAD_RESTORE") == tip, "signed branch missing, confirm protected recovery")
        else:
            require(confirmed["head"] == prior and old == confirmed["body"], "signed head diverged")
    else:
        require(pending and not prior, "incomplete protected signing record")
    return tip, record


def reserve(tip, record, commit, digest, now, root, prior, entries=()):
    floor = 0
    for key in ("confirmed", "pending"):
        if key not in record:
            continue
        item = record[key]
        require(item["body"]["published_at"] <= now, "publication clock moved backwards")
        floor = max(floor, item["body"]["sequence"])
        old = item["root"]["extensions"].get("relay_revocations")
        if old:
            new = root["extensions"].get("relay_revocations")
            require(new and new["revision"] >= old["revision"] and set(old["disabled"]) <= set(new["disabled"]),
                    "relay revocations regressed")
            if old["revision"] == new["revision"]:
                require(new == old and item["root"]["extensions"].get("relays") == root["extensions"].get("relays"),
                        "relay revision reused")
    body = payload(commit, digest, floor + 1, now)
    pending = reservation(body, root, prior)
    history = relay_publication.identity_history(record)
    pending["identities"] = relay_publication.extend_history(history, entries)
    if "relay_revocations" in root["extensions"]:
        pending["replacements"] = relay_publication.protected_policy(record)["replacements"]
    # Each failed attempt still consumes its reserved sequence.
    new_tip = relay_store.append(relay_store.ARCHIVE, tip, dict(record, pending=pending),
                                 f"chore: reserve catalog signature {floor+1}")
    return new_tip, pending


def publish(private, now, expected="", *, public=None):
    source = git("rev-parse", "HEAD")
    require(source == remote(HEAD), "master changed")
    commit = remote(CAT)
    require(not expected or commit == expected, "unexpected catalog tip")
    prior = remote(BRANCH)
    old = previous = None
    if prior:
        fetch(BRANCH, prior)
        previous = blob(prior, FILE, MAX_HEAD)
        old = verify(previous)
        require(old["published_at"] <= now, "publication clock moved backwards")
    tip, record = historical_record(prior, old, previous, commit, public)
    current = old and old["commit"] == commit and old["expires_at"] - now > RENEW and "pending" not in record
    if current and not relay_publication.enabled():
        print("catalog head current", commit)
        return
    fetch(CAT, commit)
    index = blob(commit, CATALOG_INDEX, PART_BYTES)
    digest = sha(index)
    root = json.loads(index)
    require(root["catalog_id"] == CATALOG_ID and root["version"] == CATALOG_INDEX_VERSION and
            git("ls-tree", "--name-only", commit, "--", INDEX_MARKER + digest) == INDEX_MARKER + digest,
            "catalog has no verified index marker")
    if prior and old["commit"] == commit:
        require(old["index_sha256"] == digest, "index changed for the same commit")
    state_tip = remote(relay_store.STATE)
    entries = relay_publication.check_signed_target(commit, index, now)
    if current:
        print("catalog head current", commit)
        return
    tip, pending = reserve(tip, record, commit, digest, now, root, prior, entries)
    body = pending["body"]
    sequence = body["sequence"]
    raw = sign(body, private)
    obj = git("hash-object", "-w", "--stdin", data=raw)
    tree = git("mktree", data=f"100644 blob {obj}\t{FILE}\n".encode())
    parent = ["-p", prior] if prior else []
    identity = ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
    head = git(*identity, "commit-tree", tree, *parent, "-m", f"chore: sign catalog publication {sequence}")
    require(remote(CAT) == commit and remote(HEAD) == source and remote(BRANCH) == prior
            and remote(relay_store.STATE) == state_tip,
            "publication changed before signing")
    git("push", "origin", f"{head}:{BRANCH}")
    require(remote(BRANCH) == head, "signed publication not confirmed")
    fetch(BRANCH, head)
    received = blob(head, FILE, MAX_HEAD)
    require(received == raw, "signed bytes differ after push")
    fetch(CAT, commit)
    relay_publication.check_signed_target(commit, blob(commit, CATALOG_INDEX, PART_BYTES), now)
    confirm(tip, pending, head, received, public)
    print("published signed catalog", sequence, commit)


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == HEAD,
            "trusted branch required")
    key = os.environ.pop(KEY_ENV, "")
    require(key and os.name == "posix", "missing protected catalog signing environment")
    publish(key.encode(), int(time.time()), os.environ.get("EXPECTED_CATALOG", ""), public=verify_public)

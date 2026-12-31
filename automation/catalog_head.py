"""Bind the public catalog tip to a signed, independently discoverable release."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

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


def publish(private, now, expected=""):
    source = git("rev-parse", "HEAD")
    require(source == remote(HEAD), "master changed")
    commit = remote(CAT)
    require(not expected or commit == expected, "unexpected catalog tip")
    prior = remote(BRANCH)
    sequence = 1
    if prior:
        fetch(BRANCH, prior)
        old = verify(blob(prior, FILE, MAX_HEAD))
        require(old["published_at"] <= now, "publication clock moved backwards")
        if old["commit"] == commit:
            if old["expires_at"] - now > RENEW:
                print("catalog head current", commit)
                return
        sequence = old["sequence"] + 1
    fetch(CAT, commit)
    index = blob(commit, CATALOG_INDEX, PART_BYTES)
    digest = sha(index)
    root = json.loads(index)
    require(root["catalog_id"] == CATALOG_ID and root["version"] == CATALOG_INDEX_VERSION and
            git("ls-tree", "--name-only", commit, "--", INDEX_MARKER + digest) == INDEX_MARKER + digest,
            "catalog has no verified index marker")
    if prior and old["commit"] == commit:
        require(old["index_sha256"] == digest, "index changed for the same commit")
    raw = sign(payload(commit, digest, sequence, now), private)
    obj = git("hash-object", "-w", "--stdin", data=raw)
    tree = git("mktree", data=f"100644 blob {obj}\t{FILE}\n".encode())
    parent = ["-p", prior] if prior else []
    identity = ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
    head = git(*identity, "commit-tree", tree, *parent, "-m", f"chore: sign catalog publication {sequence}")
    require(remote(CAT) == commit and remote(HEAD) == source and remote(BRANCH) == prior,
            "publication changed before signing")
    git("push", "origin", f"{head}:{BRANCH}")
    require(remote(BRANCH) == head, "signed publication not confirmed")
    print("published signed catalog", sequence, commit)


if __name__ == "__main__":
    require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == HEAD,
            "trusted branch required")
    key = os.environ.pop(KEY_ENV, "")
    require(key and os.name == "posix", "missing protected catalog signing environment")
    publish(key.encode(), int(time.time()), os.environ.get("EXPECTED_CATALOG", ""))

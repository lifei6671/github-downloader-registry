"""Exercise the exact candidate with the original released marketplace clients."""
import base64
import json
import os
import time
from unittest.mock import patch

import catalog_head
from pathlib import Path
import shutil
import subprocess
import tempfile

import publish
from registry import LIMIT, MAIN, blob, require

SIGNED_CLIENTS = ("v0.7.0", "v0.7.1")
CLIENTS = {
    "v0.4.11": "c3c2156931a0086c2b137f5e9ab0085e059af79288ac5259ced6913e1692d6de",
    "v0.5.0": "c26e81d2518cd21d9bebefcb4404964d608588009056ffa0c7397c9bbf8adf80",
    "v0.6.0": "29329600dd7adb48ae9a34b08e9f56226c97223b7aa31dbe53fefe245ed96ce0",
    "v0.7.0": "19687e3945e54e5dae35176008f79ec716df59713a77e52756992e4d46a8587f",
    "v0.7.1": "318ab7f78518e630dc2366bbfc8b6ef572b2dc8b362767e8b7eea39a0dce8526",
}
CLIENT_URL = f"https://github.com/{MAIN}.git"
HARNESS = Path(__file__).with_name("compatibility") / "market_test.go"
TESTS = ("TestLegacyPublication", "TestCatalogInteractive")


def signed_fixture(client, candidate):
    # Exercise the production writer and the released Go decoder with an
    # ephemeral key. The protected signing secret never enters this job.
    pin = client / "internal/github/catalog-head.pub"
    require(pin.read_bytes().strip() == catalog_head.PIN.read_bytes().strip(), "client pin changed")
    private = catalog_head.openssl("genpkey", "-algorithm", "ED25519")
    public = catalog_head.openssl("pkey", "-pubout", "-outform", "DER", data=private)
    test_pin = candidate / "test.pub"
    test_pin.write_bytes(base64.b64encode(public[len(catalog_head.PUBLIC_PREFIX):]))
    digest = publish.sha((candidate / publish.CATALOG_INDEX).read_bytes())
    body = catalog_head.payload("a" * 64, digest, 1, int(time.time()))
    with patch.object(catalog_head, "PIN", test_pin):
        (candidate / catalog_head.FILE).write_bytes(catalog_head.sign(body, private))
        (candidate / "renewal.json").write_bytes(catalog_head.sign(dict(body, sequence=2), private))
        root = json.loads((candidate / publish.CATALOG_INDEX).read_bytes())
        extensions = root["extensions"]
        extensions.pop("relays", None)
        revocations = extensions.setdefault("relay_revocations", dict(version=1, revision=1, disabled=[]))
        revocations["revision"] += 1
        withdrawal = publish.compact(root)
        (candidate / "withdrawal-index.json").write_bytes(withdrawal)
        following = dict(body, sequence=3, commit="b"*64, index_sha256=publish.sha(withdrawal))
        (candidate / "withdrawal.json").write_bytes(catalog_head.sign(following, private))


def run_clients(files, previous, repository=CLIENT_URL):
    """Use pinned code in a disposable checkout, never modify the developer's tree."""
    with tempfile.TemporaryDirectory(prefix="registry-compat-") as temp:
        root = Path(temp).resolve()
        candidate = root / "candidate"
        candidate.mkdir()
        (candidate / "previous.json").write_bytes(previous or files[publish.FILE])
        for name, data in files.items():
            (candidate / name).write_bytes(data)

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=180).strip()

        git("init", "-q", "--bare", "--object-format=sha256")
        refs = [f"refs/tags/{tag}:refs/tags/{tag}" for tag in CLIENTS]
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--depth=1", repository, *refs)
        for tag, commit in CLIENTS.items():
            require(git("rev-parse", f"refs/tags/{tag}^{{commit}}") == commit, f"client tag changed: {tag}")
            print("Checking", tag, commit, flush=True)
            client = root / tag
            git("worktree", "add", "--quiet", "--detach", str(client), commit)
            package, tests, harness = "app", TESTS, HARNESS
            if tag in SIGNED_CLIENTS:
                signed_fixture(client, candidate)
                package, tests = "github", ("TestSignedPublication", "TestMarketSignedDiscovery")
                harness = HARNESS.with_name("signed_test.go")
                # Only the temporary worktree receives the disposable pin.
                # signed_fixture verifies the release's original pin first.
                shutil.copyfile(candidate / "test.pub", client / "internal/github/catalog-head.pub")
                shutil.copyfile(HARNESS.with_name("offline_test.go"),
                                client / "internal/app/registry_offline_test.go")
                tests += ("TestSignedOfflinePublication",)
            shutil.copyfile(harness, client / "internal" / package / "registry_compatibility_test.go")
            # The release's own TestCatalogInteractive transfers a mock file,
            # completes it and checks persisted download history after restart.
            env = dict(os.environ, REGISTRY_COMPAT_DIR=str(candidate), GOWORK="off")
            packages = ["./internal/github", "./internal/app"] if tag in SIGNED_CLIENTS else ["./internal/app"]
            command = ["go", "test", "-mod=readonly", "-count=1", "-v", *packages,
                       "-run", "^(" + "|".join(tests) + ")$"]
            result = subprocess.run(command, cwd=client, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, timeout=360)
            print(result.stdout, flush=True)
            result.check_returncode()
            for test in tests:
                require(f"--- PASS: {test} " in result.stdout, f"{tag}: missing or skipped {test}")


def check():
    # Reuse the writer's manifest, prior-commit and hash checks. No packaging
    # logic lives in the gate. The write job independently rechecks them.
    result = publish.check_manifest()
    if result is None:
        return
    manifest, files, _ = result
    prior = manifest["prior"]
    previous = blob(prior, publish.FILE, LIMIT) if prior else None
    run_clients(files, previous)


if __name__ == "__main__":
    check()

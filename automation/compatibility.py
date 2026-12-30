"""Exercise the exact candidate with the original released marketplace clients."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import publish
from registry import LIMIT, MAIN, blob, require

# Every release with a built-in marketplace before the stats extension.
CLIENTS = {
    "v0.4.11": "c3c2156931a0086c2b137f5e9ab0085e059af79288ac5259ced6913e1692d6de",
    "v0.5.0": "c26e81d2518cd21d9bebefcb4404964d608588009056ffa0c7397c9bbf8adf80",
    "v0.6.0": "29329600dd7adb48ae9a34b08e9f56226c97223b7aa31dbe53fefe245ed96ce0",
}
CLIENT_URL = f"https://github.com/{MAIN}.git"
HARNESS = Path(__file__).with_name("compatibility") / "market_test.go"
TESTS = ("TestLegacyPublication", "TestCatalogInteractive")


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
            shutil.copyfile(HARNESS, client / "internal/app/registry_compatibility_test.go")
            # The release's own TestCatalogInteractive transfers a mock file,
            # completes it and checks persisted download history after restart.
            env = dict(os.environ, REGISTRY_COMPAT_DIR=str(candidate), GOWORK="off")
            command = ["go", "test", "-mod=readonly", "-count=1", "-v", "./internal/app",
                       "-run", "^(" + "|".join(TESTS) + ")$"]
            result = subprocess.run(command, cwd=client, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, timeout=360)
            print(result.stdout, flush=True)
            result.check_returncode()
            for test in TESTS:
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

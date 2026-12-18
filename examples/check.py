"""Offline D3 compatibility check. Only the locked CLI interprets catalog rules."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOCK = json.loads((ROOT / "automation/tool-version.json").read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(tool, *args, reject=False):
    proc = subprocess.run([tool, *args], env={**os.environ, "PATH": ""},
                          capture_output=True, timeout=60)
    if reject:
        require(proc.returncode != 0, "invalid sample accepted")
        return
    require(proc.returncode == 0, proc.stderr.decode(errors="replace"))
    return json.loads(proc.stdout)


def verify(tool):
    digest = hashlib.sha256(tool.read_bytes()).hexdigest()
    platforms = [k for k, a in LOCK["artifacts"].items() if a["sha256"] == digest]
    require(len(platforms) == 1, "untrusted binary")
    info = run(tool, "version")
    require(info["platform"] == platforms[0] and
            all(info[k] == LOCK[k] for k in ("version", "commit", "schema_version", "match_version")),
            "incompatible tool")
    print(info, digest)


def submissions(tool, tmp):
    checkout = tmp / "baseline"
    checkout.mkdir()
    shutil.copyfile(ROOT / "catalog.source.json", checkout / "catalog.source.json")
    shutil.copytree(ROOT / "packages", checkout / "packages")
    examples = HERE / "submissions"
    for sample in sorted(examples.glob("*/*.json")):
        target = checkout / "packages" / sample.relative_to(examples)
        original = target.read_bytes()
        target.write_bytes(sample.read_bytes())
        run(tool, "validate", checkout)
        obj = json.loads(sample.read_bytes())
        for invalid in (dict(obj, display=[]), dict(obj, category_id="no-such-category"),
                        {"packages": [obj]}, dict(obj, schema_version=2)):
            target.write_bytes(json.dumps(invalid).encode())
            run(tool, "validate", checkout, reject=True)
        target.write_bytes(original)
        wrong = target.with_name("wrong-path.json")
        wrong.write_bytes(sample.read_bytes())
        run(tool, "validate", checkout, reject=True)
        wrong.unlink()
        print("accepted", sample.relative_to(examples), "and rejected 5 invalid inputs")


def replay(tool, fixture, tmp):
    snapshot = fixture / "catalog.json"
    tree = tmp / "maintenance"
    shutil.copytree(fixture / "maintenance", tree)
    package = tree / "packages/example-owner/example-app.json"
    proposal = fixture / "example-app.json"
    require(package.read_bytes() == proposal.read_bytes(), "different definitions")
    package.write_bytes(proposal.read_bytes())
    run(tool, "validate", tree)
    run(tool, "validate", snapshot)
    run(tool, "validate", proposal, reject=True)
    updated = json.loads(snapshot.read_bytes())["updated_at"]
    for index, old in enumerate(("--init", snapshot)):
        rows = tmp / f"rows-{index}.json"
        result = tmp / f"result-{index}.json"
        run(tool, "resolve", tree, old, fixture / "facts.json", rows)
        run(tool, "build", tree, old, rows, updated, result)
        diff = run(tool, "diff", old, result)
        require(diff["changed"] == (index == 0), "wrong change status")
        require(result.read_bytes() == snapshot.read_bytes(), "desktop / CLI mismatch")
    print("desktop, initializer and manual takeover agree",
          hashlib.sha256(snapshot.read_bytes()).hexdigest())


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    verify(binary)
    with tempfile.TemporaryDirectory() as directory:
        submissions(binary, Path(directory))
        if len(sys.argv) > 2:
            replay(binary, Path(sys.argv[2]), Path(directory))

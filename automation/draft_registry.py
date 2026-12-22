"""Maintainer-only handoff from a reviewed main-repo tag build. Never runs the binaries."""
import argparse
import json
from pathlib import Path
import re
import tempfile

from registry import MAIN, REPO, SHA, command, digest, require, tool_files, tool_release


def prepare(run_id, commit, draft=False):
    require(re.fullmatch(r"[1-9][0-9]*", run_id) and re.fullmatch(SHA, commit), "invalid build identity")
    run = json.loads(command("gh", "api", f"repos/{MAIN}/actions/runs/{run_id}"))
    tag = run["head_branch"]
    version = tag.removeprefix("registry-v")
    require(run["event"] == "push" and run["path"] == ".github/workflows/registry.yml" and
            run["conclusion"] == "success" and run["head_repository"]["full_name"] == MAIN and
            run["head_sha"] == commit and tool_release(version) == (REPO, tag), "unexpected build")
    with tempfile.TemporaryDirectory() as folder:
        command("gh", "run", "download", run_id, "--repo", MAIN, "--name", "registry-bundle", "--dir", folder)
        files = [Path(folder) / name for name in tool_files(version).values()]
        sums = Path(folder) / "SHA256SUMS"
        require(set(Path(folder).iterdir()) == {*files, sums} and
                all(f.is_file() and not f.is_symlink() for f in [*files, sums]), "invalid bundle")
        expected = [f"{digest(f)}  {f.name}" for f in files]
        # Windows sha256sum marks binary mode with '*', Unix uses a space.
        actual = sums.read_text(encoding="ascii").replace(" *", "  ").splitlines()
        require(actual == expected, "checksum mismatch")
        print(tag, commit, *expected, sep="\n")
        if draft:
            target = json.loads(command("gh", "api", f"repos/{REPO}/commits/master"))["sha"]
            require(re.fullmatch(SHA, target), "invalid registry commit")
            notes = (f"Registry CLI {version}\n\nhttps://github.com/{MAIN}/commit/{commit}\n"
                     f"https://github.com/{MAIN}/actions/runs/{run_id}")
            print(command("gh", "release", "create", tag, "--repo", REPO, "--target", target,
                          "--draft", "--latest=false", "--title", f"Registry CLI {tag}", "--notes", notes,
                          *files, sums).decode().strip())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="Main repository tag build run ID")
    parser.add_argument("commit", help="Full reviewed main repository build SHA")
    parser.add_argument("--draft", action="store_true", help="Create a draft in the registry repository")
    args = parser.parse_args()
    prepare(args.run_id, args.commit, args.draft)

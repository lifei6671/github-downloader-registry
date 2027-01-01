"""Append-only work logs on protected non-master refs, shared by trusted jobs."""
import os

from policy import parse
from registry import REPO, blob, command, fetch, git, remote, require
from relay_catalog import compact

STATE = "refs/heads/relay-state"
ARCHIVE = "refs/heads/catalog-signatures"
LOG = "record.json"
LIMIT = 4 << 20


def load(ref):
    tip = remote(ref)
    if not tip:
        return "", {}
    fetch(ref, tip)
    return tip, parse(blob(tip, LOG, LIMIT))


def append(ref, prior, record, message):
    require(ref == ARCHIVE, "only the signature log is writable")
    raw = compact(record)
    require(len(raw) <= LIMIT and remote(ref) == prior, "log changed or oversized")
    commit = stage(prior, raw, message)
    require(remote(ref) == prior, "log changed while staging")
    git("push", "origin", f"{commit}:{ref}")
    require(remote(ref) == commit, "log write not confirmed")
    return commit


def stage(prior, raw, message):
    # An unreferenced commit can receive the required Actions status before
    # its first push. Verify the exact tree and parent independently via Git.
    from publish import create
    tree = create("trees", tree=[dict(path=LOG, mode="100644", type="blob", content=raw.decode())])
    commit = create("commits", tree=tree, parents=[prior] if prior else [], message=message)
    fetch(commit, commit, depth=2)
    digest = git("hash-object", "--stdin", data=raw)
    require(git("ls-tree", commit) == f"100644 blob {digest}\t{LOG}" and
            git("show", "-s", "--format=%P", commit) == prior, "unexpected staged archive")
    command("gh", "api", f"repos/{REPO}/statuses/{commit}", "-f", "state=success",
            "-f", "context=registry/signature-archive",
            "-f", f"target_url=https://github.com/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    return commit

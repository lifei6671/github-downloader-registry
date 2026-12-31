"""Run from the checkout root with python3 -m unittest discover -s automation."""
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

import listings
import publish
import registry
import stats


def state_zip(state, name="state.json"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(name, json.dumps(state))
    return buf.getvalue()


class WorkflowTest(unittest.TestCase):
    def test_catalog_stats_protocol(self):
        lock = json.loads(registry.LOCK.read_bytes())
        registry.verify_lock(lock)
        for schema, match in ((1, 2), (2, 1), (2, 2), (3, 1), (True, 1), (1, 1.0)):
            with self.assertRaises(ValueError):
                registry.verify_lock(dict(lock, schema_version=schema, match_version=match))

    def test_pr_checks_against_master_while_catalog_catches_up(self):
        pending, candidate = "github:1093624725", "github:1471141160"
        old = dict(catalog_id="catalog", updated_at="2026-12-26T07:00:00Z", packages=[])
        pr = dict(number=112, head=dict(ref="dev/octans"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            event = root / "event.json"
            event.write_text(json.dumps(dict(pull_request=pr)))
            pending_file = root / "pending.json"
            package = dict(id=pending, repository=dict(id="1093624725"), release=dict(mode="latest"))
            pending_file.write_text(json.dumps(package))

            def offline(tool, op, tree, previous, *args, **kwargs):
                self.assertEqual(Path(tree), Path("."))
                self.assertEqual(json.loads(previous.read_bytes()), old)
                if op == "resolve":
                    facts, rows = args
                    observation, = json.loads(facts.read_bytes())["observations"]
                    self.assertEqual(observation["package_id"], pending)
                    self.assertEqual((observation["status"], observation["issue"]), ("unavailable", "retry"))
                    rows.write_bytes(facts.read_bytes())
                elif op == "build":
                    rows, _, output = args
                    self.assertTrue(rows.exists())
                    output.write_text(json.dumps(dict(old, packages=[package])))
                else:
                    self.fail(op)
                return b"{}"

            def trial(tool, tree, previous, tmp, *args):
                base = json.loads(previous.read_bytes())
                changed = sorted({pending, candidate} - {p["id"] for p in base["packages"]})
                (tmp / "catalog.json").write_text(json.dumps(dict(display=[dict(package_id=candidate)])))
                return {}, dict(changed=True, definitions=changed, removed=[], source_changed=False)

            with (patch.dict("os.environ", GITHUB_EVENT_PATH=str(event), BOT_ID=""),
                  patch("registry.current_pr", return_value=("base", "head")) as current,
                  patch("registry.git", return_value="base"), patch("registry.fetch"),
                  patch("registry.remote", return_value="new-publication"),
                  patch.object(Path, "glob", return_value=[pending_file]),
                  patch("registry.candidate", return_value=(candidate, "packages/example/octans.json")),
                  patch("registry.blob", return_value=json.dumps(old).encode()),
                  patch("registry.acquire", return_value="tool"), patch("registry.LOCK", event),
                  patch("registry.command", side_effect=offline), patch("registry.run_cli", side_effect=trial) as cli):
                registry.validate_pr(root)
                self.assertEqual(current.call_count, 2)
                cli.side_effect = None
                for change in (dict(definitions=[candidate, pending]), dict(removed=[pending]),
                               dict(source_changed=True)):
                    delta = dict(changed=True, definitions=[candidate], removed=[], source_changed=False)
                    cli.return_value = {}, {**delta, **change}
                    with self.subTest(change=change), self.assertRaisesRegex(ValueError, "not one package"):
                        registry.validate_pr(root)

    def test_repair_still_requires_its_published_snapshot(self):
        package = "github:123"
        pr = dict(number=1, head=dict(ref="bot/repair/123"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            event = root / "event.json"
            event.write_text(json.dumps(dict(pull_request=pr)))
            (root / "catalog.json").write_text(json.dumps(dict(display=[dict(package_id=package)])))
            delta = dict(changed=True, definitions=[package], removed=[], source_changed=False)
            with (patch.dict("os.environ", GITHUB_EVENT_PATH=str(event)),
                  patch("registry.current_pr", return_value=("base", "head")),
                  patch("registry.git", return_value="base"), patch("registry.fetch"),
                  patch("registry.remote", return_value="new-publication"),
                  patch("registry.candidate", return_value=(package, "packages/a/b.json")),
                  patch("registry.blob", return_value=b"{}"), patch("registry.acquire"),
                  patch("repair.validate_repair"), patch("registry.run_cli", return_value=({}, delta)),
                  self.assertRaisesRegex(ValueError, "publication changed")):
                registry.validate_pr(root)

    def test_trial_build_isolates_only_its_own_retry(self):
        package = "github:123"
        for candidate, retry, changed, expected in (
                (package, [package], [], registry.CandidateDeferred),
                (None, [package], [], ValueError),
                (package, ["github:456"], [], ValueError),
                (package, [package], [package], ValueError)):
            result = dict(source_commit="main", retry=retry, identity_changed=changed)
            with (self.subTest(result=result, candidate=candidate), tempfile.TemporaryDirectory() as root,
                  patch("registry.command", side_effect=[b"{}", b"{}", json.dumps(result).encode()]),
                  self.assertRaises(ValueError) as failure):
                registry.run_cli("tool", "tree", "old", Path(root), "main", True, None, candidate_id=candidate)
            self.assertIs(type(failure.exception), expected)

    def test_icon_only_submission(self):
        original = dict(id="github:123", name="app")
        first = dict(original, icon_url="https://raw.githubusercontent.com/a/b/main/logo.png")
        second = dict(first, icon_url="https://github.com/a/b/blob/main/logo.svg")
        for before, after in [(original, first), (first, second), (second, original)]:
            self.assertTrue(registry.icon_only_change(before, after))
        self.assertFalse(registry.icon_only_change(first, first))
        self.assertFalse(registry.icon_only_change(first, dict(second, name="changed")))
        for before in (original, first):
            self.assertFalse(registry.icon_only_change(before, dict(original, icon_url="")))

    def test_candidate_uses_base_artwork(self):
        name = "packages/a/b.json"
        with tempfile.TemporaryDirectory() as folder:
            tree = Path(folder) / "source"
            with patch("registry.command", return_value=name.encode()+b"\0"), \
                    patch("registry.blob", return_value=b'{"id":"github:123"}'):
                self.assertEqual(registry.candidate(tree, "base", "head"), ("github:123", name))
            self.assertEqual((tree/name).read_bytes(), b'{"id":"github:123"}')
            for icon in Path("icons").rglob("*"):
                if icon.is_file():
                    with self.subTest(path=icon):
                        self.assertEqual((tree/icon).read_bytes(), icon.read_bytes())

    def test_failed_candidate_cooldown(self):
        from discovery_state import Budget
        budget = Budget()
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            def command(_, operation, *args, **kwargs):
                if operation == "resolve":
                    (base/"state.json").write_text('{"cooldown":12345}')
                    raise subprocess.CalledProcessError(1, operation)
                return b"{}"
            with patch("registry.command", side_effect=command), self.assertRaises(subprocess.CalledProcessError):
                registry.run_cli("tool", ".", "--init", base, "base", True, None, budget)
            self.assertEqual(budget.cooldown, 12345)

    def test_tool_release_origin(self):
        for version, repo, prefix in (("0.4.1", registry.MAIN, "v"),
                                      ("0.4.10", registry.MAIN, "v"),
                                      ("0.4.11", registry.REPO, "registry-v")):
            lock = json.loads(registry.LOCK.read_bytes())
            for asset in lock["artifacts"].values():
                asset["name"] = asset["name"].replace(lock["version"], version)
            lock.update(repository=repo, tag=prefix + version, version=version)
            with tempfile.TemporaryDirectory() as folder, \
                    patch("registry.command", side_effect=FileNotFoundError) as cmd:
                with self.assertRaises(FileNotFoundError):
                    registry.acquire(Path(folder), lock)
                cmd.assert_called_once_with("gh", "release", "download", prefix + version,
                                            "--repo", repo, "--pattern",
                                            lock["artifacts"][registry.PLATFORM]["name"],
                                            "--dir", Path(folder))
                cmd.reset_mock()
                for server, tag in ((registry.MAIN, "v" + version),
                                    (registry.REPO, "registry-v" + version),
                                    (registry.REPO, "v" + version),
                                    (registry.MAIN, "registry-v" + version),
                                    ("other/repo", lock["tag"]), (repo, prefix + "0.5.0")):
                    if (server, tag) != (repo, lock["tag"]):
                        with self.subTest(server=server, tag=tag), self.assertRaises(ValueError):
                            registry.acquire(Path(folder), dict(lock, repository=server, tag=tag))
                cmd.assert_not_called()

    def test_tool_gate(self):
        lock = json.loads(registry.LOCK.read_bytes())
        registry.verify_lock(lock)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            asset = lock["artifacts"][registry.PLATFORM]
            with patch("registry.command", side_effect=FileNotFoundError) as cmd:
                with self.assertRaises(FileNotFoundError):
                    registry.acquire(base, lock)
                cmd.assert_called_once()
            tool = base / asset["name"]
            tool.write_bytes(b"not an executable")
            with patch("registry.command") as cmd:
                with self.assertRaises(ValueError):
                    registry.acquire(base, lock)
                cmd.assert_not_called()
            asset["sha256"] = registry.digest(tool)
            with patch("registry.command", return_value=b'{"platform":"other"}'):
                with self.assertRaises(ValueError):
                    registry.acquire(base, lock)
            asset["name"] = "../candidate"
            with self.assertRaises(ValueError):
                registry.verify_lock(lock)

    def test_pr(self):
        with patch("registry.command") as git:
            for change in (b"automation/tool-version.json\0", b".github/workflows/publish.yml\0",
                           b"packages/a/a.json\0packages/b/b.json\0", b"packages/a/a.json"):
                git.return_value = change
                with self.assertRaises(ValueError):
                    registry.candidate(Path("."), "base", "head")
            git.side_effect = [b"packages/a/a.json\0", b"120000 blob link"]
            with self.assertRaises(ValueError):
                registry.candidate(Path("."), "base", "head")
        event = {"number": 1, "base": {"sha": "base", "ref": "master"}, "head": {"sha": "head"},
                 "changed_files": 1, "state": "open"}
        with patch("registry.remote", return_value="base"), patch("registry.api") as api:
            for change in ({"head": {"sha": "next"}}, {"base": {"sha": "next"}}, {"changed_files": 2}):
                api.return_value = dict(event, **change)
                with self.assertRaises(ValueError):
                    registry.current_pr(event)

    def test_publication(self):
        with patch("publish.remote") as ref, patch("publish.git") as git:
            for moved in [["new"], ["old", "new"], [""]]:
                ref.side_effect = moved
                with self.assertRaises(ValueError):
                    publish.push("candidate", "old", "master")
            git.assert_not_called()
            git.side_effect = subprocess.CalledProcessError(1, "push")
            ref.side_effect = ["old", "master", "candidate"]
            publish.push("candidate", "old", "master")
            self.assertEqual(git.call_count, 1)
            ref.side_effect = ["old", "master", "old"] * 2
            with self.assertRaises(RuntimeError):
                publish.push("candidate", "old", "master")
            self.assertEqual(git.call_count, 3)

    def test_icon_only_publication(self):
        with tempfile.TemporaryDirectory() as folder, patch("publish.OUT", Path(folder)), \
                patch("publish.fetch"), patch("publish.git") as git, \
                patch("publish.remote", side_effect=lambda ref: "old" if ref == registry.CAT else "main"), \
                patch("publish.blob") as blob, patch.dict("os.environ", GITHUB_RUN_ID="1",
                                                         GITHUB_RUN_ATTEMPT="1") as env:
            data = publish.compact(dict(schema_version=1, match_version=1, catalog_id="test", revision=4,
                                        updated_at="2026-12-29T00:00:00Z", packages=[]))
            history = listings.encode({}, data)
            catalog = publish.OUT / publish.FILE
            catalog.write_bytes(data)
            icons = publish.OUT / publish.ICONS
            icons.write_text(json.dumps(dict(catalog_id="test", snapshot_hash=registry.digest(catalog),
                                             icons=[])))
            observations = publish.OUT / stats.FILE
            observations.write_bytes(stats.publication(data, {}, {}, json.loads(icons.read_bytes())))
            manifest = publish.OUT / "manifest.json"
            manifest.write_text(json.dumps(dict(source="main", prior="old", revision=4, changed=False,
                                                sha256=registry.digest(catalog), run="1", attempt="1",
                                                lock=registry.digest(registry.LOCK),
                                                icons_sha256=registry.digest(icons),
                                                stats_sha256=registry.digest(observations))))
            env["EXPECTED"] = registry.digest(manifest)
            git.side_effect = lambda cmd, *_: "main" if cmd == "rev-parse" else publish.FILE
            blob.side_effect = lambda _, name, limit: {
                publish.FILE: data, listings.FILE: history, publish.ICONS: icons.read_bytes()}[name]
            with patch("listings.bootstrap", return_value=json.loads(history)):
                _, files, parents = publish.check_manifest()
            index = files[publish.CATALOG_INDEX]
            self.assertEqual(json.loads(index)["snapshot_hash"], registry.digest(catalog))
            marker = publish.INDEX_MARKER + publish.sha(index)
            self.assertEqual(files, {marker: b"", publish.FILE: data, publish.ICONS: icons.read_bytes(), listings.FILE: history,
                                     publish.CATALOG_INDEX: index, stats.FILE: observations.read_bytes()})
            self.assertEqual(parents, ["old"])
            def tree(cmd, *args):
                if cmd == "rev-parse":
                    return "main"
                if args[-1] in (listings.FILE, publish.CATALOG_INDEX, stats.FILE, marker):
                    return args[-1]
                return "\n".join(sorted(files))
            git.side_effect = tree
            blob.side_effect = lambda _, name, limit: {
                publish.FILE: data, listings.FILE: history, publish.ICONS: icons.read_bytes(),
                publish.CATALOG_INDEX: index, stats.FILE: observations.read_bytes()}[name]
            self.assertIsNone(publish.check_manifest())
            observations.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "statistics bytes"):
                publish.check_manifest()
            observations.write_bytes(files[stats.FILE])
            icons.write_bytes(icons.read_bytes() + b" ")
            manifest.write_text(json.dumps(dict(json.loads(manifest.read_bytes()), icons_sha256=registry.digest(icons))))
            env["EXPECTED"] = registry.digest(manifest)
            blob.side_effect = lambda _, name, limit: {
                publish.FILE: data, listings.FILE: history, publish.ICONS: icons.read_bytes().rstrip(),
                publish.CATALOG_INDEX: index}[name]
            _, files, _ = publish.check_manifest()
            self.assertEqual(files[listings.FILE], history)
            icons.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "icon bytes"):
                publish.check_manifest()
            git.side_effect = None
            git.return_value = "catalog.json\nextra"
            with self.assertRaisesRegex(ValueError, "invalid publication tree"):
                publish.previous_icons("old")

    def test_icon_failure_stops_publication_and_preserves_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            out = tmp / "output"
            lock = tmp / "lock"
            lock.write_bytes(registry.LOCK.read_bytes())
            old = b'{"catalog_id":"test","revision":1}'
            pack = dict(catalog_id="test", snapshot_hash=hashlib.sha256(old).hexdigest(),
                        icons=[], apps=[dict(package_id="old", repository={}, release={})])
            def resolve(*args):
                (tmp / publish.FILE).write_text(json.dumps(dict(catalog_id="test", revision=2,
                                                              packages=[], display=[])))
                (tmp / publish.STATE).write_text(json.dumps(dict(cooldown=9999999999,
                                                               snapshot_hash="new", entries=[1])))
                return dict(revision=2, sha256=registry.digest(tmp / publish.FILE)), dict(changed=True)
            with patch("publish.OUT", out), patch("publish.LOCK", lock), patch("publish.fetch"), \
                    patch("publish.git", return_value="main"), patch("publish.restore", return_value=None), \
                    patch("publish.remote", return_value="main"), patch("publish.acquire"), \
                    patch("publish.previous_icons", return_value=json.dumps(pack).encode()), \
                    patch("publish.blob", return_value=old), patch("publish.output"), \
                    patch("publish.run_cli", side_effect=resolve), \
                    patch("publish.command", side_effect=subprocess.CalledProcessError(1, "icons")) as cmd, \
                    patch.dict("os.environ", GITHUB_RUN_ID="1", GITHUB_EVENT_NAME="push",
                               GITHUB_RUN_ATTEMPT="1", INITIALIZE="false", GH_TOKEN="fake"):
                with self.assertRaises(subprocess.CalledProcessError):
                    publish.generate(tmp)
                self.assertNotIn("GH_TOKEN", cmd.call_args.kwargs["env"])
                self.assertEqual(cmd.call_args.kwargs["env"]["REGISTRY_ICON_SOURCE"], str(Path.cwd()))
                state = json.loads((out / publish.STATE).read_bytes())
                self.assertEqual(state, dict(cooldown=9999999999, entries=[], snapshot_hash=""))
                self.assertFalse((out / "manifest.json").exists())

    def test_backfill_without_catalog_change(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            out = tmp / "output"
            state = tmp / "prior.json"
            known = dict(id="12", owner="example", name="known")
            missing = dict(id="15", owner="example", name="missing")
            date = "2026-12-29T00:00:00Z"
            old = publish.compact(dict(schema_version=1, match_version=1, catalog_id="test", revision=9,
                                       packages=[dict(id="known", repository=known),
                                                 dict(id="missing", repository=missing)]))
            sha = hashlib.sha256(old).hexdigest()
            pack = dict(catalog_id="test", snapshot_hash=sha, icons=[],
                        apps=[dict(package_id="known", repository=known, stars=0, language="", checked_at=date)])
            entries = [dict(package_id=name, next_due_at=200, failures=0)
                       for name in ("known", "missing", "retry", "deferred", "overdue")]
            entries[2]["failures"] = 1
            entries[3]["poll_at"] = 150
            entries[4]["next_due_at"] = 50
            state.write_text(json.dumps(dict(entries=entries)))
            lock = tmp / "lock"
            lock.write_bytes(registry.LOCK.read_bytes())
            app = dict(package_id="missing", repository=missing, stars=42, language="Rust", checked_at=date)
            checkpoint = dict(source_commit="main", snapshot_hash=sha, entries=entries)

            def cli(tool, operation, *args, env, **kwargs):
                if operation == "resolve":
                    prior = json.loads(Path(env["REGISTRY_STATE"]).read_bytes())
                    self.assertEqual([e["next_due_at"] for e in prior["entries"]], [200, 100, 200, 200, 50])
                    Path(env["REGISTRY_MARKET_DATA"]).write_text(json.dumps({"missing": app}))
                    Path(env["REGISTRY_STATS_DATA"]).write_text(json.dumps(
                        {"missing": dict(stars=42, language="Rust", topics=["tools"], checked_at=date)}))
                    Path(env["REGISTRY_NEXT_STATE"]).write_text(json.dumps(checkpoint))
                    return b'{"source_commit":"main"}'
                if operation == "build":
                    args[-1].write_bytes(old)
                    return json.dumps(dict(revision=9, sha256=sha))
                if operation == "diff":
                    return b'{"changed":false}'
                if operation == "icons":
                    self.assertTrue({"GH_TOKEN", "GITHUB_TOKEN"}.isdisjoint(env))
                    self.assertEqual(json.loads(Path(env["REGISTRY_STATE"]).read_bytes()), checkpoint)
                    entries[1]["icon"] = dict(checked=100)
                    Path(env["REGISTRY_NEXT_STATE"]).write_text(json.dumps(checkpoint))
                    saved = json.loads(args[1].read_bytes())
                    saved["apps"].extend(json.loads(Path(env["REGISTRY_MARKET_DATA"]).read_bytes()).values())
                    args[2].write_text(json.dumps(saved))
                return b"{}"

            with patch("publish.OUT", out), patch("publish.LOCK", lock), patch("publish.fetch"), \
                    patch("publish.git", return_value="main"), patch("publish.restore", return_value=state), \
                    patch("publish.remote", return_value="main"), patch("publish.acquire"), \
                    patch("publish.previous_icons", return_value=json.dumps(pack).encode()), \
                    patch("publish.blob", return_value=old), patch("publish.output"), \
                    patch("registry.command", side_effect=cli), patch("publish.command", side_effect=cli), \
                    patch("time.time", return_value=100), patch.dict("os.environ", GITHUB_RUN_ID="1",
                        GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1", INITIALIZE="false",
                        GH_TOKEN="fake", GITHUB_TOKEN="fake"):
                publish.generate(tmp)
            self.assertEqual(json.loads((out / publish.STATE).read_bytes()), checkpoint)
            self.assertEqual((out / publish.FILE).read_bytes(), old)
            self.assertEqual(json.loads((out / publish.ICONS).read_bytes())["apps"], pack["apps"] + [app])
            emitted = json.loads((out / stats.FILE).read_bytes())
            self.assertEqual(emitted["apps"], pack["apps"] + [dict(app, topics=["tools"])])
            manifest = json.loads((out / "manifest.json").read_bytes())
            self.assertEqual(manifest["stats_sha256"], registry.digest(out / stats.FILE))
            self.assertFalse(manifest["changed"])

    def test_partial_rotation_only_saves_progress(self):
        old = b'{"revision":26}\n'
        entry = dict(package_id="github:123", failures=0, next_due_at=500, staged={})
        checkpoint = dict(source_commit="main", snapshot_hash=publish.sha(old.rstrip()), pending=95,
                          entries=[entry], cooldown=0)
        summary = dict(source_commit="main", pending=95, packages=344)

        def cli(tool, mode, *args, **kwargs):
            if mode == "validate":
                return b"{}"
            self.assertEqual(mode, "resolve")
            self.assertIn("--rotate", args)
            Path(kwargs["env"]["REGISTRY_NEXT_STATE"]).write_bytes(publish.compact(checkpoint))
            return publish.compact(summary)

        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            out = tmp / "output"
            with (patch("publish.OUT", out), patch("publish.fetch"), patch("publish.git", return_value="main"),
                  patch("publish.restore", return_value=None), patch("publish.remote", return_value="main"),
                  patch("publish.acquire"), patch("publish.previous_icons", return_value=None),
                  patch("publish.blob", return_value=old), patch("publish.output") as output,
                  patch("registry.command", side_effect=cli), patch("publish.command") as icons,
                  patch.dict("os.environ", GITHUB_EVENT_NAME="push", GITHUB_RUN_ATTEMPT="1", INITIALIZE="false")):
                publish.generate(tmp)
            output.assert_not_called()
            icons.assert_not_called()
            state = out / publish.STATE
            self.assertEqual(list(out.iterdir()), [state])
            self.assertTrue(publish.rotation_due("47 0 * * *", 30, state, 100))
            publish.backfill_missing_apps(state, None, 100, "0.4.16", {})
            self.assertEqual(json.loads(state.read_bytes()), checkpoint)

    def test_partial_rotation_cannot_approve_a_submission(self):
        partial = dict(source_commit="main", pending=1, packages=2)
        with (tempfile.TemporaryDirectory() as folder,
              patch("registry.command", side_effect=[b"{}", b"{}", publish.compact(partial)]),
              self.assertRaisesRegex(ValueError, "unexpected partial resolution")):
            registry.run_cli("tool", ".", "old", Path(folder), "main", True, None)

    def test_delayed_daily_slot(self):
        daily, other = "47 12 * * *", "47 0,3,6,9,15,18,21 * * *"
        deadline = 1800000000
        self.assertTrue(publish.rotation_due(daily, 31, None, deadline))
        self.assertFalse(publish.rotation_due(other, 100, None, deadline))
        self.assertTrue(publish.rotation_due(other, 101, None, deadline))
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text(json.dumps({"entries": [{"next_due_at": deadline + 86400},
                                                     {"next_due_at": deadline}]}))
            self.assertFalse(publish.rotation_due(other, 31, state, deadline - 1))
            self.assertTrue(publish.rotation_due(other, 31, state, deadline))

    def test_state(self):
        with patch.dict("os.environ", GITHUB_RUN_ATTEMPT="2"):
            with self.assertRaises(ValueError):
                publish.generate(None)
        now = 1800000000
        state = dict(source_repo_id=registry.SOURCE, schema_version=1, match_version=1,
                     catalog_id=json.loads(Path("catalog.source.json").read_bytes())["catalog_id"],
                     checked=now, cooldown=0, entries=[], snapshot_hash=hashlib.sha256(b"x").hexdigest())
        self.assertTrue(publish.state_bytes(state_zip(state), b"x\n", now, True))
        for old in (b"", b"previous", b"x"):
            cooldown = dict(state, cooldown=now + 90)
            with self.assertRaises(RuntimeError):
                publish.state_bytes(state_zip(cooldown), old, now, False)
            with self.assertRaises(ValueError):
                publish.state_bytes(state_zip(cooldown), old, now+91, False)
        for raw, old, success in ((state_zip(state), b"x", False), (state_zip(state), b"y", True),
                                  (state_zip(state, "../state.json"), b"x", True),
                                  (state_zip(dict(state, checked=0)), b"x", True),
                                  (state_zip(dict(state, source_repo_id="fake")), b"x", True)):
            with self.assertRaises(ValueError):
                publish.state_bytes(raw, old, now, success)
        run = dict(id=1, run_number=1, run_attempt=1, path=publish.WORKFLOW, head_repository={"id": int(registry.SOURCE)},
                   head_branch="master", event="schedule", status="completed", conclusion="success",
                   created_at="2027-01-15T08:00:00Z")
        self.assertTrue(publish.usable(run, 2, now))
        for change in (dict(status="cancelled"), dict(event="pull_request_target"), dict(run_number=3), dict(run_attempt=2),
                       dict(head_branch="catalog"), dict(path="evil"), dict(head_repository={"id": 0})):
            self.assertFalse(publish.usable(dict(run, **change), 2, now))

    def test_newest_run_wins_even_when_artifact_ids_decrease(self):
        now = 1800000000
        run = dict(id=10, run_number=1, run_attempt=1, path=publish.WORKFLOW,
                   head_repository={"id": int(registry.SOURCE)}, head_branch="master",
                   event="workflow_dispatch", status="completed", conclusion="success",
                   created_at="2027-01-15T08:00:00Z")
        latest = dict(run, id=20, run_number=2)
        state = dict(source_repo_id=registry.SOURCE, schema_version=1, match_version=1,
                     catalog_id=json.loads(Path("catalog.source.json").read_bytes())["catalog_id"],
                     checked=now, cooldown=0, entries=[], snapshot_hash=hashlib.sha256(b"x").hexdigest())

        def fetch(path):
            if path.startswith("actions/workflows/"):
                return {"workflow_runs": [run, latest]}
            artifacts = []
            for owner, artifact in ((10, 200), (20, 100)):
                if path.startswith(f"actions/runs/{owner}/artifacts"):
                    artifacts.append(dict(id=artifact, workflow_run={"id": owner}, name="rotation",
                                          expired=False, size_in_bytes=300))
            return {"artifacts": artifacts}

        def download(_, __, path):
            return state_zip(state if path.endswith("/100/zip") else dict(state, checked=now - 60, cooldown=0))

        with patch.dict("os.environ", GITHUB_RUN_ID="30", GITHUB_RUN_NUMBER="3"), \
                patch("publish.api", side_effect=fetch), patch("publish.command", side_effect=download), \
                patch("publish.time.time", return_value=now), patch("publish.time.sleep"), \
                tempfile.TemporaryDirectory() as folder:
            restored = publish.restore(Path(folder), b"x")
            self.assertEqual(json.loads(restored.read_bytes())["checked"], now)
            latest["conclusion"] = "failure"
            state["cooldown"] = now + 60
            with self.assertRaises(RuntimeError):
                publish.restore(Path(folder), b"x")

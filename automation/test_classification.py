import unittest
from pathlib import Path
from classification import classify
from policy import parse
from policy import load, validate_classification


class ClassificationPolicy(unittest.TestCase):
    def test_dictionary(self):
        config = load()["classification"]
        config["mode"] = "off"
        for key, target in config["strong"].items():
            with self.subTest(key=key):
                bad = dict(config, strong=dict(config["strong"], **{key: "unknown"}))
                with self.assertRaises(ValueError):
                    validate_classification(bad, [])
        for bad in (dict(config, mode="active"),
                    dict(config, weak=config["strong"]),
                    dict(config, synonyms={"coding-agent": "file-sync"}),
                    dict(config, phrases={"xyz": "cli"})):
            with self.assertRaises(ValueError):
                validate_classification(bad, [])


class ClassTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load()["classification"]

    def test_purpose_mapping(self):
        from policy import dictionary
        mapping = self.cfg["purpose_categories"]
        self.assertEqual(mapping.keys(), dictionary()["purposes"].keys())
        for topic, tag in [("yaml-processor", "structured-data"), ("youtube-downloader", "video-downloader"),
                           ("podcast-manager", "podcast-player"), ("wrong-notebook", "mistake-notebook")]:
            result = classify(self.cfg, dict(topics=[topic]))
            self.assertEqual((result["category"], result["tags"]), (mapping[tag], [tag]))
        for word in ["file-synchronization", "文件同步"]:
            self.assertEqual(classify(self.cfg, dict(description=word))["scores"], {"transfer": 3})
        self.assertIsNone(classify(self.cfg, dict(topics=["shell"]))["category"])
        for update in [dict(purpose_categories=dict(mapping, shell="unknown")),
                       dict(phrases={"文件同步": "shell"}), dict(phrases={"yaml-processor": "file-sync"})]:
            with self.assertRaises(ValueError):
                validate_classification(self.cfg | update, [])

    def test_normalized_phrases(self):
        for phrase in ["Sync Your Files", "SYNCHRONISING files", "file_synchronization",
                       "Syncing FILES", "file‑sync", "文件同步", "文件同步工具"]:
            text = "支持 " + phrase + "!"
            sample = dict(description=text)
            result = classify(self.cfg, sample)
            self.assertEqual(result["scores"], {"transfer": 3})
            self.assertIn(result["evidence"][0]["phrase"], text)
            self.assertEqual(sample["description"], text)
        for text in ["searches directories", "Search files", "finding folders and finding files"]:
            self.assertEqual(classify(self.cfg, dict(description=text))["scores"], {"files": 3})
        for text in ["async files", "resync files", "file syncers", "client", "notebook"]:
            self.assertFalse(classify(self.cfg, dict(description=text))["scores"])
        duplicate = classify(self.cfg, dict(description="synchronise files and file-sync"))
        self.assertEqual(duplicate["scores"], {"transfer": 3})

    def test_exclusions(self):
        for text in ["SDK for a podcast manager", "A browser extension for a YouTube downloader",
                     "Library to sync files", "Not a file sync tool", "文件同步插件", "不支持文件同步"]:
            result = classify(self.cfg, dict(description=text, topics=["file-sync"]))
            self.assertIsNone(result["category"])
            self.assertEqual(result["tags"], [])
        for name in ["file-sync-plugin", "file_sync_SDK", "file-sync.bindings", "file-sync-library"]:
            with self.subTest(name=name):
                result = classify(self.cfg, dict(name="example/" + name, topics=["file-sync"]))
                self.assertEqual((result["reason"], result["category"], result["suggestion"], result["tags"]),
                                 ("context", None, None, []))
        for text in ["Without file sync", "No longer supports file sync", "Not designed for file sync",
                     "File sync is not supported", "File sync not supported", "File sync isn't supported",
                     "File sync is no longer available", "Does not support automatic file sync",
                     "File sync is not yet supported", "File sync is not currently supported",
                     "File sync is not a feature of this tool", "File sync settings. File sync is unsupported.",
                     "不支持自动文件同步", "文件同步暂不支持。", "文件同步不支持。", "文件同步尚不支持。"]:
            self.assertEqual(classify(self.cfg, dict(topics=["file-sync"], description=text))["reason"], "context")
        for text in ["File sync without ads", "File sync, not telemetry", "文件同步，不支持广告", "文件同步不支持广告"]:
            self.assertEqual(classify(self.cfg, dict(name="sdk/file-sync", topics=["file-sync"],
                                                      description=text))["category"], "transfer")

    def test_corroboration(self):
        for topics, text, tag in [
                ("mirroring", "Mirror and remotely control an Android phone", "device-control"),
                ("cli", "A terminal fuzzy finder", "fuzzy-finder"),
                ("sync synchronization", "Sync your files continuously", "file-sync"),
                ("git diff", "A pager for git diff", "git-diff"),
                ("markdown", "View Markdown in your terminal", "markdown-viewer"),
                ("turn", "A TURN server", "turn-server"),
                ("terminal", "A terminal emulator", "terminal-emulator"),
                ("regex search", "Search files recursively", "file-search"),
                ("filesystem search", "An alternative to 'find'", "file-search"),
                ("file-sharing", "Send files over your local network", "file-transfer"),
                ("autojump shell", "A cd command replacement", "directory-navigation")]:
            with self.subTest(tag=tag):
                result = classify(self.cfg, dict(description=text, topics=topics.split()))
                self.assertEqual((result["rule"], result["score"]), ("P2", 6))
                self.assertIn(tag, result["tags"])
                self.assertIsNone(classify(self.cfg, dict(description=text))["category"])
                self.assertIsNone(classify(self.cfg, dict(topics=topics.split()))["category"])

    def test_context_and_conflict(self):
        for topics, text in [
                ("cli", "Command line tool"), ("sync", "Database synchronization"),
                ("sync cloud-storage", "Encrypted backup"), ("turn", "WebRTC client"),
                ("git", "Code review"), ("search", "Find files"), ("cli", "File search"),
                ("search regex", "Search your calendar"), ("yaml", "A YAML parser"),
                ("file-sharing", "Upload screenshots"), ("terminal", "Themes for a terminal emulator"),
                ("turn", "TURN server and terminal emulator"),
                ("file-sharing terminal", "Terminal emulator and alternative to AirDrop")]:
            result = classify(self.cfg, dict(topics=topics.split(), description=text))
            self.assertIsNone(result["category"], text)
        for groups in [{"file-sync": ["sync sync"]}, {"file-sync": ["video-player"]},
                       {"bogus": ["sync"]}]:
            with self.assertRaises(ValueError):
                validate_classification(dict(self.cfg, corroboration=groups), [])

    def test_description_variants(self):
        samples = parse((Path(__file__).parent / "testdata/market_samples.json").read_bytes())
        by_name = {s["name"].split("/")[-1]: s["topics"] for s in samples}
        variants = {
            "scrcpy": "Mirror and remotely control an Android phone from your computer.",
            "fzf": "A terminal fuzzy finder for interactive filtering.",
            "syncthing": "Sync your files continuously across devices.",
            "rclone": "A command-line tool to sync files with cloud storage.",
            "delta": "A syntax-highlighted pager for reviewing git changes.",
            "glow": "View Markdown in your terminal.",
            "yt-dlp": "A tool for downloading videos and audio from websites.",
            "coturn": "An open-source TURN server.",
            "yq": "A portable processor for YAML and JSON.",
            "termux-app": "A terminal emulator and Linux environment on Android.",
            "AntennaPod": "Listen to podcasts on your Android phone.",
            "ripgrep": "Search files recursively for a regular expression.",
            "localsend": "Send files and messages over your local network.",
            "fd": "A fast utility to find files and folders.",
        }
        expected = {"scrcpy": "remote", "fzf": "cli", "syncthing": "transfer", "rclone": "transfer",
                    "delta": None, "glow": "documents", "yt-dlp": "downloads", "coturn": "network",
                    "yq": "development", "termux-app": "cli", "AntennaPod": "audio",
                    "ripgrep": "files", "localsend": "transfer", "fd": "files"}
        self.assertEqual({k: classify(self.cfg, dict(description=v, topics=by_name[k]))["category"]
                          for k, v in variants.items()}, expected)

    def test_confidence_and_suggestions(self):
        for topics, text, confidence, category, suggestion in [
                ("file-sync", "Sync files", "high", "transfer", None),
                ("sync", "Sync files", "corroborated", "transfer", None),
                ("", "JSON processor", "medium", None, "development"),
                ("video watch", "A streaming front-end", "medium", None, "video"),
                ("ls files", "An alternative to ls", "medium", None, "files"),
                ("cli syntax-highlighting", "A cat(1) clone", "medium", None, "files"),
                ("desktop windows", "A collection of utilities", "medium", None, "system"),
                ("cli", "Command line", "low", None, None),
                ("video-player screen-capture", "Live streaming", "low", None, None),
                ("ls files", "Plugin alternative to ls", "low", None, None)]:
            d = classify(self.cfg, dict(description=text, topics=topics.split()))
            self.assertEqual((d["confidence"], d["category"], d["suggestion"]),
                             (confidence, category, suggestion))
            if not category:
                self.assertEqual((d["rule"], d["tags"]), ("manual", []))

    def test_shadow_isolated_from_submission(self):
        from classification import decide, verify_decision
        from unittest.mock import patch
        from discover import collect, Budget
        policy = load()
        policy["submission"].update(dry_run=False, test_ids=[])
        policy["quality"]["mode"] = "off"
        sample = dict(license="MIT", topics=["developer-tools"], description="JSON processor")
        candidate = dict(id="101", name="example/tool", stars=500)
        seed = dict(candidate, sample=sample, status="ready", package="{}")
        def scan(mode):
            policy["classification"]["mode"] = mode
            state = dict(history=dict(complete=True, known=[], records={}))
            with patch("discover.cli", return_value=seed) as cli:
                capture = {} if mode == "report" else None
                rows, counts = collect(None, policy, Budget(), state, 1800000000, [candidate], capture)
                cli.assert_called_once()
            decision = state["decisions"][0]
            self.assertNotIn("shadow", decision)
            if capture is not None:
                from comparison import predictions
                decision = predictions(policy, [decision], capture)[0]
            return rows, counts, decision
        original, counts, off = scan("off")
        self.assertNotIn("metadata", off)
        self.assertTrue(original)
        reported, after, decision = scan("report")
        self.assertEqual((original, counts), (reported, after))
        self.assertEqual(off["classification"], decision["classification"])
        self.assertEqual(decision["shadow"]["suggestion"], "development")
        self.assertEqual(decision["metadata"]["description"], sample["description"])
        rows, counts, active = scan("active")
        self.assertFalse(rows)
        self.assertEqual(counts["manual_review"], 1)
        prediction, proof = decide(policy, sample)
        with self.assertRaises(ValueError):
            verify_decision(policy, sample, dict(category_id=prediction["suggestion"],
                            description=sample["description"]), proof)

    def test_topics(self):
        for topic, category in self.cfg["strong"].items():
            result = classify(self.cfg, dict(topics=[topic]))
            self.assertEqual((result["category"], result["score"]), (category, 8))
            self.assertIsNone(classify(self.cfg, dict(topics=[topic + "-extra"]))["category"])
        for topic in ("android-app", "tauri", "electron", "multimedia", "cli"):
            self.assertIsNone(classify(self.cfg, dict(topics=[topic]))["category"])
        sample = dict(topics=["ai-coding", "coding-agent", "developer-tools"])
        self.assertEqual(classify(self.cfg, sample)["score"], 8)
        approved = dict(category_id="development", tags=["manual"])
        self.assertEqual(classify(self.cfg, sample, approved)["tags"], ["manual"])

    def test_real_topics(self):
        data = parse((Path(__file__).parent / "testdata/market_samples.json").read_bytes())
        by_id = {x["id"]: x for x in data}
        for key, want in (("1087925615", "ai"), ("1475861404", "development"), ("13428264", "capture")):
            self.assertEqual(classify(self.cfg, by_id[key])["category"], want)

    def test_threshold(self):
        def evaluate(name="", description="", topics=None):
            return classify(self.cfg, dict(name=name, description=description, topics=topics or []))
        self.assertEqual(evaluate("note-launcher", "Application Launcher")["rule"], "P2")
        self.assertIsNone(evaluate("client")["category"])
        self.assertEqual(evaluate("client")["score"], 0)
        self.assertEqual(evaluate("shell-prompt", topics=["cli", "shell"])["score"], 5)
        self.assertEqual(evaluate("application-launcher", "launcher clipboard-manager")["score"], 9)
        self.assertEqual(evaluate("", "launcher clipboard-manager")["rule"], "manual")
        self.assertEqual(evaluate("launcher", "launcher developer tools unit testing")["margin"], 3)
        self.assertEqual(evaluate("launcher", "launcher unit testing", ["developer-tools"])["rule"], "manual")
        self.assertEqual(evaluate("launcher", "launcher unit testing")["rule"], "P2")
        self.assertEqual(evaluate("launcher", "unit testing")["rule"], "manual")
        self.assertEqual(evaluate("", "launcher application launcher")["score"], 3)
        self.assertEqual(evaluate("file-sync", "支持文件同步")["category"], "transfer")

    def test_conflict(self):
        for example in (dict(topics=["video-player", "video-downloader"]),
                        dict(topics=["video-player"], name="org/video-downloader"),
                        dict(topics=["video-player"], description="视频下载 video downloader")):
            result = classify(self.cfg, example)
            self.assertEqual((result["category"], result["reason"], result["tags"]), (None, "conflict", []))
            self.assertEqual(len(result["evidence"]), 2)
            self.assertTrue(result["runner"])
        self.assertIsNone(classify(self.cfg, dict(readme="use video-player"))["category"])

    def test_verified_tags_and_topic_changes(self):
        from classification import decide, verify_decision
        from discover import proposal
        from unittest.mock import patch
        import json
        cfg = load()
        cfg["classification"]["mode"] = "active"
        sample = dict(topics=["file-sync", "cli"])
        choice, proof = decide(cfg, sample)
        row = dict(id="12", category=choice["category"], conflict=False, sample=sample, class_proof=proof)
        package = dict(category_id="transfer", tags=["cli", "file-sync"])
        with patch("discover.cli", return_value=dict(id="12", status="ready", package=json.dumps(package))) as cli:
            plan = proposal(None, row, None, [], cfg, None)
            self.assertEqual(cli.call_args.args[1]["tags"], package["tags"])
            verify_decision(cfg, sample, package, plan["class_proof"])
        for bad in (dict(package, tags=["cli"]), dict(package, category_id="video")):
            with self.assertRaises(ValueError):
                verify_decision(cfg, sample, bad, proof)
        with self.assertRaises(ValueError):
            verify_decision(cfg, dict(topics=sample["topics"] + ["electron"]), package, proof)

    def test_reviewed_and_blind(self):
        from market_replay import compare, metrics
        rows = list(compare())
        self.assertEqual(len(rows), 34)
        self.assertEqual(len({r["id"] for r in rows}), 34)
        self.assertTrue(all(row["preserved"] for row in rows))

        result = metrics(rows)
        self.assertEqual((result["automatic"], result["correct"], result["wrong"]), (24, 24, 0))
        self.assertEqual((result["suggested"], result["agreed"], result["unresolved"]), (7, 7, 3))
        self.assertEqual((result["coverage"], result["accuracy"], result["assisted_coverage"]),
                         (70.6, 100, 91.2))
        self.assertTrue(all(not row["tags"] for row in rows if not row["predicted"]))
        only_suggestions = [r for r in rows if r["suggestion"]]
        self.assertIsNone(metrics(only_suggestions)["accuracy"])
        incorrect = dict(rows[0], expected="files")
        self.assertEqual(metrics([incorrect] + only_suggestions)["wrong"], 1)
        self.assertEqual(metrics([incorrect] + only_suggestions)["accuracy"], 0)

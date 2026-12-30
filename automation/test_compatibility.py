"""Check the publication gate without fetching a client or using credentials."""
from pathlib import Path
import unittest
from unittest.mock import patch

import compatibility as gate


class ClientCompatibility(unittest.TestCase):
    def test_gate_must_succeed_before_the_write_job(self):
        import yaml
        jobs = yaml.safe_load(Path(".github/workflows/publish.yml").read_text(encoding="utf-8"))["jobs"]
        verify = jobs["compatibility"]
        self.assertEqual(verify["permissions"], {"contents": "read"})
        self.assertEqual(verify["needs"], "generate")
        self.assertFalse(verify.get("continue-on-error"))
        self.assertEqual(set(jobs["stage"]["needs"]), {"generate", "compatibility"})
        self.assertNotIn("always()", jobs["stage"].get("if", ""))
        self.assertTrue(any("publication/stats.json" in step.get("with", {}).get("path", "")
                            for step in jobs["generate"]["steps"]))
        run, = [step for step in verify["steps"] if step.get("run") == "python3 automation/compatibility.py"]
        self.assertFalse(run.get("continue-on-error"))
        self.assertIn("needs.generate.outputs.manifest", run["env"]["EXPECTED"])

    def test_gate_checks_writer_bytes_and_does_not_swallow_errors(self):
        files = {"catalog.json": b"candidate", "stats.json": b"optional"}
        with patch("publish.check_manifest", return_value=({"prior": "base"}, files, ["base"])), \
                patch("compatibility.blob", return_value=b"previous"), \
                patch("compatibility.run_clients", side_effect=ValueError("incompatible")) as verify:
            with self.assertRaisesRegex(ValueError, "incompatible"):
                gate.check()
            verify.assert_called_once_with(files, b"previous")
        with patch("publish.check_manifest", return_value=None), patch("compatibility.run_clients") as verify:
            gate.check()
            verify.assert_not_called()

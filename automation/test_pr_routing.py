"""Exercise the actual Actions shell steps offline, without a GitHub token."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
TOOLS = shutil.which("bash") and shutil.which("jq") and importlib.util.find_spec("yaml")


@unittest.skipUnless(TOOLS, "requires bash, jq and PyYAML")
class PullRequestRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import yaml

        def jobs(name):
            return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]

        cls.feedback = jobs("feedback.yml")["feedback"]["steps"]
        cls.trusted = jobs("validate.yml")

    def shell(self, script, **env):
        return subprocess.run(["bash", "-eo", "pipefail", "-c", script],
                              env={"PATH": os.environ["PATH"], **env},
                              text=True, capture_output=True, check=True).stdout

    def test_only_owner_maintenance_in_this_repo_skips_package_checks(self):
        self.assertEqual(self.feedback[1]["if"], "steps.route.outputs.kind != 'maintenance'")
        self.assertEqual(self.trusted["validate"]["if"], "needs.route.outputs.kind == 'package'")
        owner, repo, branch = 3665700, 1500376503, "dev/maintenance-close-submission-issue"
        for author, source, ref, expected in [
            (owner, repo, branch, "maintenance"),
            (owner, repo + 1, branch, "package"),
            (owner + 1, repo, branch, "package"),
            (owner, repo, "dev/Maintenance-test", "package"),
            (owner, repo, "dev/maintenance", "package"),
            (370553769, repo, "bot/discover/1461974437", "package"),
            (owner, repo, "dev/ordinary", "package"),
        ]:
            pr = dict(state="open", user=dict(id=author), base=dict(ref="master", repo=dict(id=repo)),
                      head=dict(ref=ref, repo=dict(id=source)))
            with self.subTest(pr=pr), tempfile.TemporaryDirectory() as folder:
                event = Path(folder)/"event.json"
                event.write_text(json.dumps(dict(pull_request=pr)))
                for step in (self.feedback[0], self.trusted["route"]["steps"][0]):
                    output = self.shell(step["run"], GITHUB_EVENT_PATH=event, GITHUB_OUTPUT="/dev/stdout")
                    self.assertEqual(output.strip(), "kind=" + expected)

    def test_feedback_allows_split_rename_only_for_transfer(self):
        script = 'gh() { echo "$FILES"; }\n' + self.feedback[1]["run"]
        files = [dict(filename="packages/a/app.json", status="removed"),
                 dict(filename="packages/b/app.json", status="added")]
        self.shell(script, FILES=json.dumps([files]), TRANSFER="true")
        for enabled, paths in [("false", files), ("true", files+[files[0]]),
                               ("true", [files[0], dict(files[1], filename="automation/registry.py")])]:
            with self.assertRaises(subprocess.CalledProcessError):
                self.shell(script, FILES=json.dumps([paths]), TRANSFER=enabled)

    def test_only_completed_package_validation_can_report_success(self):
        report = self.trusted["report"]
        self.assertEqual(set(report["needs"]), {"route", "validate"})
        self.assertEqual(report["if"], "always() && !cancelled()")
        stub = """
gh() {
  case "$2" in
    */pulls/1) echo '{"state":"open","head":{"sha":"head"},"base":{"ref":"master","sha":"base"}}' ;;
    */git/ref/heads/master) echo "$MASTER" ;;
    */statuses/head) echo "$@" ;;
    *) return 1 ;;
  esac
}
"""
        def run(route, result, routed="success", master="base"):
            return self.shell(stub + report["steps"][0]["run"], ROUTE=route, RESULT=result,
                              ROUTE_RESULT=routed, MASTER=master, BASE="base", HEAD_SHA="head",
                              GITHUB_REPOSITORY="owner/repo", NUMBER="1")

        for route, result, routed, expected in [
            ("maintenance", "skipped", "success", "pending"),
            ("maintenance", "success", "success", "failure"),
            ("package", "success", "success", "success"),
            ("package", "failure", "success", "failure"),
            ("package", "skipped", "success", "failure"),
            ("", "skipped", "failure", "failure"),
            ("package", "success", "failure", "failure"),
        ]:
            with self.subTest(route=route, result=result, routed=routed):
                args = run(route, result, routed).split()
                self.assertIn("context=registry/validated", args)
                self.assertIn("state=" + expected, args)
        with self.assertRaises(subprocess.CalledProcessError):
            run("package", "success", master="new-base")

"""Exercise the installer in a disposable home, even when real CLIs exist."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


class InstallerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.home = base / "학생's home"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), PATH=str(base))
        self.repo = base / "repo"
        (self.repo / "web").mkdir(parents=True)
        shutil.copyfile(Path(__file__).with_name("install.py"), self.repo / "install.py")
        (self.repo / "web/index.html").write_text("<title>study</title>")
        (self.repo / "studyloop.py").write_text(
            "import json,sys\nprint(json.dumps([sys.argv[1:],sys.stdin.read()]))\n")
        self.root = self.home / ".studyloop"
        self.launcher = self.home / ".local/bin/studyloop"
        self.skill = self.home / ".agents/skills/studyloop/SKILL.md"
        self.claude = self.home / ".claude/settings.json"
        self.gemini = self.home / ".gemini/settings.json"

    def call(self, *args, fails=False):
        result = subprocess.run([sys.executable, "-B", str(self.repo / "install.py"), *args],
                                env=self.env, cwd=self.home, capture_output=True, text=True)
        self.assertEqual(result.returncode != 0, fails, result)
        return result

    def test_merge_repeat_and_uninstall(self):
        original = {"theme": "학생", "hooks": {"BeforeTool": [], "BeforeAgent": [
            {"hooks": [{"type": "command", "command": "other"}]}]}}
        self.gemini.parent.mkdir()
        self.gemini.write_text(json.dumps(original))
        self.call("install", "--all")
        snapshot = self.gemini.read_bytes()
        self.call("--all")
        self.assertEqual(self.gemini.read_bytes(), snapshot)
        backups = list((self.root / "backups").rglob("settings.json"))
        self.assertEqual([p.read_bytes() for p in backups], [json.dumps(original).encode()])
        self.call("doctor")
        for host, path, event in (("gemini", self.gemini, "BeforeAgent"),
                                  ("claude", self.claude, "UserPromptSubmit")):
            groups = json.loads(path.read_text())["hooks"][event]
            self.assertEqual(len(groups), 2 if host == "gemini" else 1)
            cmd = groups[-1]["hooks"][0]["command"]
            self.assertEqual(shlex.split(cmd), [sys.executable, str(self.root / "studyloop.py"),
                                                 "hook", host])
            payload = '{"session_id":"id","prompt":"study"}'
            out = subprocess.check_output(["/bin/sh", "-c", cmd], input=payload,
                                          env=self.env, text=True)
            self.assertEqual(json.loads(out), [["hook", host], payload])
        out = subprocess.check_output([self.launcher, "one two", "$HOME"], input="",
                                      env=self.env, text=True)
        self.assertEqual(json.loads(out)[0], ["one two", "$HOME"])
        self.assertIn("CODEX_THREAD_ID", self.skill.read_text())
        self.assertIn("correct|wrong|hint", self.skill.read_text())
        self.assertEqual((self.root / "web/index.html").read_text(), "<title>study</title>")
        db = self.root / "studyloop.db"
        db.write_bytes(b"keep")
        self.call("uninstall", "--claude")
        self.assertEqual(json.loads(self.claude.read_text()), {})
        self.call("doctor")
        self.skill.write_text("modified")
        self.call("doctor", fails=True)
        self.call("uninstall")
        self.call("uninstall")
        self.assertEqual(self.skill.read_text(), "modified")
        self.assertEqual(json.loads(self.gemini.read_text()), original)
        self.assertEqual(db.read_bytes(), b"keep")
        self.assertFalse(self.launcher.exists())
        self.assertFalse((self.root / "studyloop.py").exists())

    def test_real_hooks_share_profile(self):
        source = Path(__file__).resolve().parent
        for asset in ("studyloop.py", "web/index.html"):
            shutil.copyfile(source / asset, self.repo / asset)
        self.call("--all")

        def send(path, event, message):
            obj = json.loads(path.read_text())
            command = obj["hooks"][event][0]["hooks"][0]["command"]
            payload = json.dumps({"session_id": event, "prompt": message})
            output = subprocess.check_output(["/bin/sh", "-c", command], env=self.env,
                                             text=True, input=payload)
            result = json.loads(output)["hookSpecificOutput"]
            self.assertEqual(result["hookEventName"], event)
            return result["additionalContext"]

        send(self.gemini, "BeforeAgent", "공부하자")
        send(self.claude, "UserPromptSubmit", "시험 준비")
        send(self.claude, "UserPromptSubmit", "앞으로 자세히")
        self.assertIn("단계별 자세히", send(self.gemini, "BeforeAgent", "다음"))
        before = subprocess.check_output([self.launcher, "profile"], env=self.env)
        self.call("uninstall")
        self.call("--codex")
        self.assertEqual(before, subprocess.check_output([self.launcher, "profile"], env=self.env))

    def test_detection_and_explicit_selection(self):
        self.call("install", fails=True)
        self.gemini.parent.mkdir()
        self.call()
        self.assertTrue(self.gemini.exists())
        self.assertFalse(self.claude.exists())
        self.call("--host", "claude", "--codex", "--happy")
        self.call("doctor", "--all")
        self.launcher.chmod(0o600)
        self.call("doctor", fails=True)
        self.call("install")
        self.call("doctor")

    def test_happy(self):
        config = self.home / ("Happy/Config" if sys.platform=="darwin" else "happy/config") / "AGENTS.md"
        config.parent.mkdir(parents=True)
        config.write_text("Keep this")
        self.call()
        self.call("--happy")
        self.assertEqual(config.read_text().count("<!-- studyloop:start -->"),1)
        self.call("doctor")
        self.call("uninstall")
        self.assertEqual(config.read_text(),"Keep this")

    def test_preflight_preserves_unrelated_files(self):
        self.gemini.parent.mkdir()
        for bad in ("{", '{"hooks":[]}', '{"x":1,"x":2}', '{"hooks":{"BeforeAgent":{}}}'):
            self.gemini.write_text(bad)
            self.call("install", "--all", fails=True)
            self.assertFalse(self.claude.exists())
            self.assertEqual(self.gemini.read_text(), bad)
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("user launcher")
        self.call("--claude", fails=True)
        self.assertFalse(self.claude.exists())
        self.assertEqual(self.launcher.read_text(), "user launcher")

    def test_upgrade_and_later_user_edits(self):
        self.call("--claude")
        (self.repo / "web/index.html").write_text("new")
        self.call("--claude")
        self.assertEqual((self.root / "web/index.html").read_text(), "new")
        obj = json.loads(self.claude.read_text())
        extra = {"type": "command", "command": "echo keep"}
        obj["hooks"]["UserPromptSubmit"][0]["hooks"].append(extra)
        self.claude.write_text(json.dumps(obj))
        self.call("uninstall")
        self.assertEqual(json.loads(self.claude.read_text())["hooks"]["UserPromptSubmit"],
                         [{"hooks": [extra]}])


if __name__ == "__main__":
    unittest.main()

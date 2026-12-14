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


EXTRA_ASSETS = ("cards.py", "learning.py", "desk.py", "web/desk.html")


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
        for asset in EXTRA_ASSETS:
            fixture = (f"# fixture for {asset}\ndef initialize(db):\n    pass\n"
                       if asset.endswith(".py") else "<title>desk</title>\n")
            (self.repo / asset).write_text(fixture)
        self.root = self.home / ".studyloop"
        self.manifest = self.root / "installation.json"
        self.launcher = self.home / ".local/bin/studyloop"
        self.skill = self.home / ".agents/skills/studyloop/SKILL.md"
        self.claude = self.home / ".claude/settings.json"
        self.gemini = self.home / ".gemini/settings.json"
        happy_dir = "Happy/Config" if sys.platform == "darwin" else "happy/config"
        self.happy = self.home / happy_dir / "AGENTS.md"

    def call(self, *args, fails=False, interpreter=None):
        command = [sys.executable, "-B"]
        if interpreter is not None:
            # macOS may report the resolved executable when invoked through a symlink.
            command.extend(["-c", "import runpy, sys\n"
                            "sys.argv.pop(0)\n"
                            "sys.executable = sys.argv.pop(0)\n"
                            "runpy.run_path(sys.argv[0], run_name='__main__')\n", str(interpreter)])
        result = subprocess.run([*command, str(self.repo / "install.py"), *args, "--no-launch"],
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
        for asset in ("studyloop.py", "web/index.html", *EXTRA_ASSETS):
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
        self.call("--host", "auto", fails=True)
        self.gemini.parent.mkdir()
        self.call()
        self.assertFalse(self.gemini.exists())
        self.call("doctor", "--standalone")
        self.call("--host", "auto")
        self.assertTrue(self.gemini.exists())
        self.assertFalse(self.claude.exists())
        self.call("--host", "claude", "--codex", "--happy")
        self.call("doctor", "--all")
        self.launcher.chmod(0o600)
        self.call("doctor", fails=True)
        self.call("install")
        self.call("doctor")

    def test_default_discovery_without_happy_config(self):
        self.call()
        self.call("doctor", "--skill")
        self.assertFalse(self.happy.parent.exists())
        text = self.skill.read_text()
        for key in ("시험공부하자", "turn SESSION", "start SESSION", "--assignment"):
            self.assertIn(key, text)
        self.call("uninstall", "--skill")
        self.assertFalse(self.skill.exists())

    def test_happy(self):
        self.happy.parent.mkdir(parents=True)
        self.happy.write_text("Keep this")
        self.call()
        self.assertEqual(self.happy.read_text(), "Keep this")
        self.call("--happy")
        self.assertEqual(self.happy.read_text().count("<!-- studyloop:start -->"), 1)
        self.call("doctor")
        self.call("uninstall")
        self.assertEqual(self.happy.read_text(), "Keep this")

    def test_standalone_file_ownership_and_uninstall(self):
        self.call("doctor", "--standalone", fails=True)
        self.call("--standalone", "--happy", fails=True)
        self.call("--standalone")
        self.call("doctor")
        self.call("doctor", "--standalone")
        self.assertFalse(self.happy.parent.exists())
        self.assertFalse(self.skill.exists())
        self.assertEqual(json.loads(self.manifest.read_text())["hosts"], {})
        for asset in EXTRA_ASSETS:
            self.assertEqual((self.root / asset).read_bytes(), (self.repo / asset).read_bytes())

        self.call("uninstall", "--happy")
        self.call("doctor", "--standalone")
        (self.root / "cards.py").unlink()
        self.call("doctor", "--standalone", fails=True)
        self.call("--standalone")
        desk = self.root / "web/desk.html"
        desk.write_text("user changes")
        self.call("doctor", "--standalone", fails=True)
        self.assertIn("unmanaged or modified", self.call("--standalone", fails=True).stderr)
        self.call("uninstall", "--standalone")
        self.assertEqual(desk.read_text(), "user changes")
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.launcher.exists())
        for asset in set(EXTRA_ASSETS) - {"web/desk.html"}:
            self.assertFalse((self.root / asset).exists())
        self.call("uninstall")

    def test_standalone_upgrades_existing_hosts_without_touching_them(self):
        old_python = Path(self.env["PATH"]) / "old-python"
        old_python.symlink_to(sys.executable)
        self.call("--happy", "--codex", "--gemini", interpreter=old_python)
        host_paths = (self.happy, self.skill, self.gemini)
        before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in host_paths]
        # Model a manifest written before the new files were part of the installer.
        state = json.loads(self.manifest.read_text())
        self.assertEqual(state["python"], str(old_python))
        for asset in EXTRA_ASSETS:
            (self.root / asset).unlink()
            del state["files"][str(self.root.relative_to(self.home) / asset)]
        self.manifest.write_text(json.dumps(state))

        self.call("install", "--standalone")
        self.call("doctor", "--standalone")
        self.call("doctor")
        self.assertEqual(json.loads(self.manifest.read_text())["hosts"], state["hosts"])
        self.assertIn(str(old_python), self.launcher.read_text())
        self.assertEqual([(path.read_bytes(), path.stat().st_mtime_ns) for path in host_paths], before)
        self.assertFalse((self.root / "backups").exists())
        self.call("uninstall", "--standalone", fails=True)

        happy_config = self.happy.read_bytes()
        self.happy.write_text("<!-- studyloop:end -->")
        self.call()
        self.call("doctor", "--standalone")
        self.assertEqual(self.happy.read_text(), "<!-- studyloop:end -->")
        self.happy.write_bytes(happy_config)
        before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in host_paths]

        manifest = self.manifest.read_bytes()
        old_python.unlink()
        (self.repo / "cards.py").write_text("# pending update\n")
        for args in ((), ("--standalone",), ("--gemini",)):
            self.assertIn("Installed Python interpreter unavailable", self.call(*args, fails=True).stderr)
        self.assertEqual(self.manifest.read_bytes(), manifest)
        self.assertNotEqual((self.root / "cards.py").read_bytes(), (self.repo / "cards.py").read_bytes())
        self.assertEqual([(path.read_bytes(), path.stat().st_mtime_ns) for path in host_paths], before)
        self.call("--happy", "--codex", "--gemini")
        self.call("doctor")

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

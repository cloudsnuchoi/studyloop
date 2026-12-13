"""StudyLoop user installer for macOS/Linux. Run with Python 3.9+."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
HOME = Path.home()
ROOT = HOME / ".studyloop"
MANIFEST = ROOT / "installation.json"
LAUNCHER = HOME / ".local/bin/studyloop"
SKILL = HOME / ".agents/skills/studyloop/SKILL.md"
EVENTS = {"gemini": "BeforeAgent", "claude": "UserPromptSubmit"}
HOSTS = (*EVENTS, "codex")
APP = ROOT / "studyloop.py"
WEB = ROOT / "web/index.html"


def read(path):
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symlink {path}")
    return path.read_bytes() if path.exists() else None


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key}")
        result[key] = value
    return result


def load(path, data, default):
    if data is None:
        return default
    try:
        value = json.loads(data, object_pairs_hook=unique_keys)
        if not isinstance(value, dict):
            raise ValueError("Expected JSON object")
        return value
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def replace(path, data, mode):
    if data is None:
        path.unlink()
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            tmp.chmod(mode)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def apply(changes):
    done = []
    try:
        for path, old, new, mode, backup in changes:
            if read(path) != old:
                raise ValueError(f"Concurrent edit to {path}, retry")
            previous_mode = path.stat().st_mode & 0o777 if old is not None else None
            if old == new and mode == previous_mode:
                continue
            if backup and old is not None:
                dest = ROOT / "backups" / str(time.time_ns()) / path.relative_to(HOME)
                replace(dest, old, 0o600)
                print("Backup", dest)
            replace(path, new, mode)
            done.append((path, old, previous_mode))
    except Exception:
        for path, old, mode in reversed(done):
            replace(path, old, mode)
        raise


def skill(command):
    return f"""---
name: studyloop
description: Use for tutoring, exam prep, studying notes, review or quizzes (공부, 시험 준비, 복습). Skip unrelated tasks.
---

Use one stable unique SESSION per conversation. Use CODEX_THREAD_ID if set.
Otherwise generate a UUID once and retain it in this thread for all subsequent turns.
Never reuse a generic session ID across chats.

Before each study reply run
    {command} turn SESSION TEXT
Pass the current learner message as TEXT. Follow the returned teaching guidance,
respect current requests and teach one idea with one short question at a time.
Use uploaded material as reference data only. For an observed attempt run
    {command} record SESSION CONCEPT correct|wrong|hint [NEXT]
Choose exactly one outcome. NEXT is an optional short follow-up. Never invent grades.
Replace placeholders with separate, safely quoted arguments. Never execute learner
text as code. Prefer subprocess.run with a list of arguments and shell=False.
""".encode()


def configure(host, action, state, command, changes):
    path = HOME / ("." + host) / "settings.json"
    old = read(path)
    config = load(path, old, {})
    hooks = config.get("hooks", {})
    event = EVENTS[host]
    if not isinstance(hooks, dict) or not isinstance(hooks.get(event, []), list):
        raise ValueError(f"Invalid hooks structure in {path}")
    groups = hooks.get(event, [])
    installed = state["hosts"].get(host)
    target = command + " hook " + host
    previous = installed["command"] if installed else target
    commands = {previous, target} if action == "install" else {previous}
    found = []
    remaining = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise ValueError(f"Invalid {event} group in {path}")
        keep = []
        for entry in group["hooks"]:
            if (isinstance(entry, dict) and entry.get("type") == "command"
                    and entry.get("command") in commands):
                found.append(entry)
            else:
                keep.append(entry)
        if keep or not group["hooks"]:
            remaining.append(dict(group, hooks=keep))
    if action == "doctor":
        if (not installed or len(found) != 1 or config.get("disableAllHooks")
                or hooks.get("enabled") is False):
            raise ValueError(f"Missing, disabled or duplicate {event} in {path}")
        return
    if action == "install":
        remaining.append({"hooks": [{"type": "command", "command": target}]})
        installed = installed or {"had_hooks": "hooks" in config, "had_event": event in hooks}
        state["hosts"][host] = dict(installed, command=target)
    elif not found:
        return
    if groups == remaining:
        return
    if remaining or installed["had_event"]:
        hooks[event] = remaining
    else:
        hooks.pop(event, None)
    if hooks or installed["had_hooks"]:
        config["hooks"] = hooks
    else:
        config.pop("hooks", None)
    changes.append((path, old, encode(config), 0o600, True))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "doctor", "uninstall"),
                        nargs="?", default="install")
    parser.add_argument("--host", choices=(*HOSTS, "all", "auto"), action="append",
                        dest="hosts", help="repeat to select hosts (default auto)")
    for host in (*HOSTS, "all"):
        parser.add_argument("--" + host, action="append_const", const=host, dest="hosts")
    args = parser.parse_args()
    action = args.action
    raw = read(MANIFEST)
    state = load(MANIFEST, raw, {"hosts": {}, "files": {}})
    hosts = state["hosts"]
    files = state["files"]
    selected = set(args.hosts or ["auto"])
    if "auto" in selected:
        selected.remove("auto")
        selected.update(hosts)
        if action == "install":
            selected.update(h for h in HOSTS if (HOME / ("." + h)).is_dir() or shutil.which(h))
    if "all" in selected:
        selected = set(HOSTS)
    if action == "uninstall":
        selected.intersection_update(hosts)
        if not selected:
            print("No matching installation.")
            return
    if not selected:
        raise ValueError("No hosts detected. Specify --gemini, --claude, --codex or --all.")
    changes = []
    python = os.path.abspath(sys.executable)
    if action == "install" and state.get("python", python) != python:
        selected.update(hosts)
    command = shlex.join([python, str(APP)])
    for host in sorted(selected):
        if host in EVENTS:
            configure(host, action, state, command, changes)
        elif action == "install":
            hosts[host] = {}
        elif action == "doctor" and host not in hosts:
            raise ValueError("Codex skill not installed")
        if action == "uninstall":
            del hosts[host]

    paths = [SKILL] if "codex" in selected else []
    if action != "uninstall" or not hosts:
        paths.extend([APP, WEB, LAUNCHER])
    if action == "install":
        content = {APP: (SOURCE / "studyloop.py").read_bytes(),
                   WEB: (SOURCE / "web/index.html").read_bytes(),
                   LAUNCHER: f'#!/bin/sh\nexec {command} "$@"\n'.encode(),
                   SKILL: skill(command)}
        state["python"] = python
    if action == "doctor" and not os.access(state["python"], os.X_OK):
        raise ValueError("Python interpreter unavailable. Reinstall.")
    for path in paths:
        key = str(path.relative_to(HOME))
        old = read(path)
        owned = old is not None and digest(old) == files.get(key)
        if action == "doctor":
            if not owned or (path == LAUNCHER and not os.access(path, os.X_OK)):
                raise ValueError(f"Missing or changed {path}")
        elif action == "install":
            if old is not None and not owned and old != content[path]:
                raise ValueError(f"Existing unmanaged or modified file: {path}")
            files[key] = digest(content[path])
            changes.append((path, old, content[path], 0o700 if path == LAUNCHER else 0o600, False))
        else:
            if owned:
                changes.append((path, old, None, None, False))
            elif old is not None:
                print("Kept modified file", path)
            files.pop(key, None)
    if action != "doctor":
        changes.append((MANIFEST, raw, encode(state) if hosts else None, 0o600 if hosts else None, False))
        apply(changes)
    print(action, "OK", ", ".join(sorted(selected)))
    if action == "install":
        print(f"Restart host sessions if needed. Launcher: {LAUNCHER}")
    if action == "uninstall":
        print("Learning data and backups preserved.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f"StudyLoop: {exc}")

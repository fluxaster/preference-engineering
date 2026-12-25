"""Connect the library to each tool, check that it really works, and disconnect cleanly."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .db import ROOT, WHERE, config, save
from .native import home_of, installed

ENTRY = ROOT / "scripts/judgment/hook_entry.py"
MARK = "judgment/hook_entry.py"
BEGIN, END = "<!-- personal-judgment:begin -->", "<!-- personal-judgment:end -->"
PLUGIN = "personal-judgment-hooks"
READY = "personal-judgment ready"
WINDOWS = os.name == "nt"


# --- Commands that survive every shell -------------------------------------

def plain(text):
    """True when cmd, PowerShell, Git Bash and sh all read the text as one word."""
    return re.fullmatch(r"[\w./:\\~+@%=-]+", text) is not None and "%" not in text


def word(arg):
    """One shell word where possible. Git Bash drops backslashes, and PowerShell cannot start a quoted program,
    so on Windows a folder with a space goes by its short name."""
    text = str(arg).replace("\\", "/") if WINDOWS else str(arg)
    if not WINDOWS or plain(text):
        return text
    done = []
    for part in text.split("/"):
        if part and not plain(part):
            buffer = ctypes.create_unicode_buffer(1024)
            if 0 < ctypes.windll.kernel32.GetShortPathNameW("/".join([*done, part]), buffer, 1024) < 1024:
                part = re.split(r"[\\/]", buffer.value)[-1]
        done.append(part)
    return "/".join(done)


def command(*args, powershell=False):
    parts = [word(a) for a in args]
    line = " ".join(p if plain(p) else f'"{p}"' for p in parts)
    return "& " + line if powershell and not plain(parts[0]) else line


def judge(*args):
    return command(sys.executable, "-I", "-B", "-X", "utf8", ROOT / "scripts/judge.py", *WHERE, *args)


def _hook(**extra):
    args = (sys.executable, "-I", "-B", "-X", "utf8", ENTRY, *WHERE)
    hook = {"type": "command", "command": command(*args), "timeout": 10, **extra}
    if WINDOWS and not all(plain(word(a)) for a in args) and "additionalContextLimit" not in extra:
        hook.update(command=command(*args, powershell=True), shell="powershell")
    return hook


# --- Reading and writing other tools' settings -----------------------------

def _load(path):
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8-sig") or "{}")
    except ValueError as e:
        raise ValueError(f"{path} is not valid JSON, nothing was changed: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object, nothing was changed")
    return data


def _backup(path):
    backup = path.with_name(path.name + ".before-personal-judgment")
    if path.is_file() and not backup.exists():
        shutil.copy2(path, backup)


def _hooks(path, data):
    hooks = data.setdefault("hooks", {})
    if (not isinstance(hooks, dict) or not all(isinstance(groups, list) for groups in hooks.values())
            or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for groups in hooks.values() for g in groups)):
        raise ValueError(f"{path} has an unexpected hooks section, nothing was changed")
    return hooks


def _store(path, data):
    _backup(path)
    save(path.resolve(), data)


def _is_ours(hook):
    return isinstance(hook, dict) and MARK in str(hook.get("command", "")).replace("\\", "/")


def _without_ours(groups):
    out = []
    for group in groups if isinstance(groups, list) else ():
        if isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(map(_is_ours, group["hooks"])):
            group = dict(group, hooks=[h for h in group["hooks"] if not _is_ours(h)])
            if not group["hooks"]:
                continue
        out.append(group)
    return out


def _set_hooks(path, wanted):
    """Replace only our own hooks. The file is untouched when nothing changes, so approvals stay valid."""
    data = _load(path)
    before = json.dumps(data, sort_keys=True)
    hooks = _hooks(path, data)
    ours = [(event, h) for event, groups in hooks.items() for g in groups if isinstance(g, dict)
            for h in g.get("hooks") or () if _is_ours(h)]
    if sorted(map(repr, ours)) == sorted(repr((event, h)) for event, g in wanted.items() for h in g["hooks"]):
        return False
    for event in {*hooks, *wanted}:
        groups = _without_ours(hooks.get(event)) + ([wanted[event]] if event in wanted else [])
        if groups:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    if not hooks:
        data.pop("hooks")
    if json.dumps(data, sort_keys=True) != before:
        _store(path, data)
    return True


def rules():
    """For tools without hooks: a paragraph for their global rules file."""
    return (f"{BEGIN}\n## 个人偏好\n\n"
            "用户的偏好库记录了过去的纠正和改稿。动手写、改、做设计或做关键取舍之前，先运行下面的命令看目录：\n\n"
            f"`{judge('atlas')}`\n\n"
            "有相关场景就在命令后面加上场景名，读完细则再开始；带图的案例先看图。"
            "闲聊、简单问答或没有相关场景时跳过。用户本轮的要求永远优先。\n"
            f"{END}")


def _set_rules(path, text):
    old = path.read_text("utf-8") if path.is_file() else ""
    body = re.sub(rf"\n*{re.escape(BEGIN)}.*?{re.escape(END)}\n*", "\n\n", old, flags=re.S).strip("\n")
    new = "\n\n".join(x for x in (body, text) if x) + "\n" if body or text else ""
    if new.strip() != old.strip():
        path.parent.mkdir(parents=True, exist_ok=True)
        _backup(path)
        path.write_text(new, "utf-8")


# --- One connector per tool ------------------------------------------------

def _claude(on, home):
    group = {"hooks": [_hook()]}
    wanted = {"UserPromptSubmit": group, "SessionStart": {"matcher": "compact", **group}}
    _set_hooks(home / "settings.json", wanted if on else {})


def _codex(on, home):
    if not on:
        _set_rules(home / "AGENTS.md", "")
        _set_hooks(home / "hooks.json", {})
        return
    group = {"hooks": [_hook(additionalContextLimit=9000)]}
    wanted = {"UserPromptSubmit": group, "SessionStart": {"matcher": "compact", **group}}
    changed = _set_hooks(home / "hooks.json", wanted)
    _set_rules(home / "AGENTS.md", rules() if config().get("enabled") else "")
    if changed or not _codex_approved():
        return "在 Codex 里输入 /hooks，信任命令里带 personal-judgment 的两条。"


def _codex_approved():
    """Codex keeps approvals in config.toml, one table per hook."""
    toml = home_of("codex") / "config.toml"
    file = home_of("codex") / "hooks.json"
    hooks = _hooks(file, _load(file))
    text = toml.read_text("utf-8", "replace").replace("\\\\", "\\") if toml.is_file() else ""
    for event, name in (("UserPromptSubmit", "user_prompt_submit"), ("SessionStart", "session_start")):
        for i, group in enumerate(hooks.get(event, ())):
            for j, hook in enumerate(group.get("hooks", ())):
                if _is_ours(hook) and f"hooks.json:{name}:{i}:{j}" not in text:
                    return False
    return True


def _antigravity(on, home):
    folder = home / "config/plugins" / PLUGIN
    if not on:
        for name in ("hooks.json", "plugin.json"):
            (folder / name).unlink(missing_ok=True)
        return
    if any(MARK in p.read_text("utf-8", "replace").replace("\\\\", "/").replace("\\", "/")
           for p in (home / "config/plugins").glob("*/hooks.json") if p.parent != folder):
        return
    hook = {"type": "command", "command": command(sys.executable, "-I", "-B", "-X", "utf8", ENTRY, *WHERE), "timeout": 10}
    save(folder / "plugin.json", {"name": PLUGIN, "version": "2.1.0", "description": "本地个人偏好"})
    save(folder / "hooks.json", {"personal-judgment-global": {"PreInvocation": [hook]}})


CONNECT = {"claude": _claude, "codex": _codex, "antigravity": _antigravity}


def connect(names):
    """Returns what is left for the user to do."""
    return [todo for name in names if (todo := CONNECT[name](True, home_of(name)))]


def places(name):
    """Every folder of this tool that was ever connected."""
    return {home_of(name), *map(Path, (config().get("homes") or {}).get(name, ()))}


def disconnect():
    """Returns what could not be disconnected. One broken file must not keep the others connected."""
    problems = []
    for name, off in CONNECT.items():
        for home in places(name):
            try:
                off(False, home)
            except (OSError, ValueError) as e:
                problems.append(f"{name}：{e}")
    return problems


def mention():
    """Codex also has a written reminder, which follows pause and resume."""
    if "codex" in connected():
        for home in places("codex"):
            if home.is_dir():
                _set_rules(home / "AGENTS.md", rules() if config().get("enabled") else "")


# --- Does it really work? --------------------------------------------------

def git_bash():
    if os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"):
        return os.environ["CLAUDE_CODE_GIT_BASH_PATH"]
    git = shutil.which("git")
    guesses = [Path(git).resolve().parents[1] / "bin/bash.exe", Path(git).resolve().parents[2] / "bin/bash.exe"] if git else []
    guesses.append(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe")
    return next((str(p) for p in guesses if p.is_file()), None)


def fire(hook):
    """Run a registered hook the way its tool does."""
    line = hook["command"]
    if not WINDOWS:
        args = ["sh", "-c", line]
    elif hook.get("shell") == "powershell" or not git_bash():
        args = ["powershell", "-NoProfile", "-Command", line]
    else:
        args = [git_bash(), "-c", line]
    try:
        done = subprocess.run(args, input=b'{"self_test": true}', capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return "" if READY.encode() in done.stdout else (done.stderr or done.stdout or b"no output").decode("utf-8", "replace").strip()[-300:]


def _registered(name):
    file = {"claude": "settings.json", "codex": "hooks.json"}.get(name)
    if name == "antigravity":
        for p in (home_of(name) / "config/plugins").glob("*/hooks.json"):
            for groups in _load(p).values():
                for h in groups.get("PreInvocation", ()) if isinstance(groups, dict) else ():
                    if _is_ours(h):
                        return {"PreInvocation": h}
        return {}
    path = home_of(name) / file
    return {event: h for event, groups in _hooks(path, _load(path)).items()
            for g in groups if isinstance(g, dict) for h in g.get("hooks") or () if _is_ours(h)}


def check(names):
    out = []
    for name in names:
        found = _registered(name)
        need = {"PreInvocation"} if name == "antigravity" else {"UserPromptSubmit", "SessionStart"}
        problem = "没有接上" if not need <= set(found) else next(filter(None, map(fire, found.values())), "")
        out.append({"name": name + " 提醒", "ok": not problem, **({"problem": problem} if problem else {})})
    return out


def connected():
    """Tools chosen at install time."""
    cfg = config()
    return [n for n in (cfg["tools"] if "tools" in cfg else installed()) if n in CONNECT]

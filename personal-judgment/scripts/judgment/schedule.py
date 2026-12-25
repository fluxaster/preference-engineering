"""The daily study: one scheduled command that starts an AI only when there is something new to learn."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import time

from .db import HOME, MARKER, ROOT, SETTINGS, WHERE, config, open_db, save
from .hosts import WINDOWS, command, judge
from .scan import scan

TASK = "PersonalJudgment-Daily"
LABEL = "com.personal-judgment.daily"
CRON_MARK = "# personal-judgment daily"
RUNNERS = ("claude", "codex")
LOGIN = {"claude": ["auth", "status"], "codex": ["login", "status"]}
QUIET = {"creationflags": 0x08000000} if WINDOWS else {}  # No console window.
LOG = HOME / "daily.log"


def _python():
    windowless = Path(sys.executable).with_name("pythonw.exe")
    return windowless if WINDOWS and windowless.is_file() else Path(sys.executable)


def _args():
    return ["-I", "-B", "-X", "utf8", str(ROOT / "scripts/judge.py"), *WHERE, "daily"]


def prompt():
    text = (ROOT / "references/daily.md").read_text("utf-8")
    return f"{MARKER}\n" + text.replace("<SKILL_DIR>", ROOT.as_posix()).replace("<JUDGE>", judge())


def signed_in(runner, exe, path=None):
    """False only when the tool says so. Versions without the question get the benefit of the doubt."""
    try:
        done = subprocess.run([exe, *LOGIN[runner]], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                              env={**os.environ, "PATH": path or os.environ.get("PATH", "")}, **QUIET)
    except (OSError, subprocess.TimeoutExpired):
        return False
    said = (done.stdout + done.stderr).decode("utf-8", "replace").lower().replace(" ", "")
    return '"loggedin":false' not in said and "notloggedin" not in said


def choose(first=None, exe=None, path=None):
    """(runner, exe, signed in): the preferred tool if it can work, otherwise any that can."""
    found = []
    for runner in dict.fromkeys([first or RUNNERS[0], *RUNNERS]):
        here = exe if runner == first and exe and Path(exe).is_file() else shutil.which(runner, path=path)
        if here:
            if signed_in(runner, here, path):
                return runner, here, True
            found.append((runner, here, False))
    return found[0] if found else (None, None, False)


# --- Setting it up ---------------------------------------------------------

def install(at="09:20", runner=None, model=None):
    """Returns what is left for the user to do, or None."""
    hour, minute = (int(x) for x in at.split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("time must look like 09:20")
    manual = f"没有自动设好每天整理。请在常用的 AI 工具里建一个每日定时任务，内容用这条命令的输出：{judge('daily', '--print')}"
    found, exe, ready = choose(runner)
    if not found:
        return manual
    if runner and found != runner:
        model = None
    save(SETTINGS, dict(config(), study={"runner": found, "exe": exe, "model": model, "at": at,
                                         "path": os.environ.get("PATH", "")}))
    try:
        (_windows if WINDOWS else _mac if sys.platform == "darwin" else _cron)(hour, minute)
    except (OSError, subprocess.SubprocessError) as e:
        return manual + f"（原因：{str(getattr(e, 'stderr', None) or e).strip()[:200]}）"
    if not ready:
        return login_first(found)


def login_first(runner):
    return f"每天整理要用命令行里的 {runner}，它还没有登录。在终端里运行一次 {'codex login' if runner == 'codex' else 'claude'} 登录就好。"


def problem():
    """Why the daily study cannot run, or an empty string."""
    study = config().get("study") or {}
    if not exists():
        return "定时任务不见了"
    runner, _, ready = choose(study.get("runner"), study.get("exe"), study.get("path"))
    return "" if ready else login_first(runner) if runner else "没有找到 claude 或 codex 命令"


def _powershell(script, **env):
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference='Stop';" + script],
                          env={**os.environ, **env}, capture_output=True, text=True, errors="replace", timeout=60, **QUIET)


def _windows(hour, minute):
    # A missed run starts as soon as the computer is on again.
    done = _powershell(
        "$a=New-ScheduledTaskAction -Execute $env:PJ_EXE -Argument $env:PJ_ARGS;"
        "$t=New-ScheduledTaskTrigger -Daily -At $env:PJ_AT;"
        "$s=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Hours 2);"
        "Register-ScheduledTask -TaskName $env:PJ_TASK -Action $a -Trigger $t -Settings $s -Force | Out-Null",
        PJ_EXE=str(_python()), PJ_ARGS=subprocess.list2cmdline(_args()), PJ_AT=f"{hour:02d}:{minute:02d}", PJ_TASK=TASK)
    if done.returncode:
        raise OSError(done.stderr.strip())


def _plist():
    return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def _mac(hour, minute):
    path, domain = _plist(), f"gui/{os.getuid()}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": [str(_python()), *_args()],
                                     "StartCalendarInterval": {"Hour": hour, "Minute": minute}}))
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True, capture_output=True, text=True)


def _crontab():
    done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    if done.returncode and "no crontab" not in done.stderr:  # Writing now would erase jobs we could not read.
        raise OSError("crontab -l: " + (done.stderr.strip() or "failed"))
    return done.stdout.splitlines() if not done.returncode else []


def _write_crontab(lines):
    subprocess.run(["crontab", "-"], input="".join(x + "\n" for x in lines), text=True, check=True, capture_output=True)


def _cron(hour, minute):
    line = f"{minute} {hour} * * * {command(_python(), *_args())} {CRON_MARK}"
    _write_crontab([*(x for x in _crontab() if CRON_MARK not in x), line])


def uninstall():
    if WINDOWS:
        done = _powershell("Get-ScheduledTask | Where-Object TaskName -eq $env:PJ_TASK | "
                           "Unregister-ScheduledTask -Confirm:$false", PJ_TASK=TASK)
        if done.returncode:
            raise OSError(done.stderr.strip()[:300])
    elif sys.platform == "darwin":
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        _plist().unlink(missing_ok=True)
    elif shutil.which("crontab"):
        lines = _crontab()
        kept = [x for x in lines if CRON_MARK not in x]
        if kept != lines:
            _write_crontab(kept)


def exists():
    if WINDOWS:
        return _powershell("Get-ScheduledTask -TaskName $env:PJ_TASK | Out-Null", PJ_TASK=TASK).returncode == 0
    if sys.platform == "darwin":
        return _plist().is_file()
    try:
        return any(CRON_MARK in x for x in _crontab())
    except OSError:
        return False


# --- Running it ------------------------------------------------------------

def _command(runner, exe, model=None):
    model = ["--model", model] if model else []
    if runner == "codex":
        # A sandboxed run on Windows cannot start the user's Python or read the skill folder.
        return [exe, "exec", "--skip-git-repo-check", "--sandbox", "danger-full-access", *model, "-"]
    return [exe, "-p", "--allowedTools=Bash,PowerShell,Read,Write,Edit,Glob,Grep", *model]


def daily():
    started = time.time()
    report = {"at": time.strftime("%Y-%m-%d %H:%M"), "ok": True}
    try:
        with closing(open_db()) as db:
            scan(db)
            waiting = report["waiting"] = db.execute("select count(*) from events where state='pending'").fetchone()[0]
    except sqlite3.Error as e:
        report.update(ok=False, message=f"偏好库暂时打不开（{e}），下次会再试")
        save(HOME / "last-run.json", report)
        return report
    study = config().get("study")
    if not waiting:
        report["message"] = "没有新对话，没有启动 AI"
    elif not study:
        report.update(ok=False, message="还没有设好每天整理，运行 install")
    elif not (picked := choose(study["runner"], study["exe"], study.get("path")))[2]:
        report.update(ok=False, message=login_first(picked[0]) if picked[0] else "没有找到 claude 或 codex 命令")
    else:
        runner, exe, _ = picked
        report["runner"] = runner
        model = study.get("model") if runner == study["runner"] else None
        env = {**os.environ, "PJ_STUDY": "1", "PATH": study.get("path") or os.environ.get("PATH", "")}
        try:
            done = subprocess.run(_command(runner, exe, model), input=prompt().encode(), cwd=HOME, env=env, capture_output=True,
                                  timeout=6600, **QUIET)
            said, steps = (x.decode("utf-8", "replace").strip() for x in (done.stdout, done.stderr))
            text, code = said or steps, done.returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            text, steps, code = f"{type(e).__name__}: {e}", "", 1
        old = LOG.read_text("utf-8", "replace")[-200000:] if LOG.is_file() else ""
        LOG.write_text(f"{old}\n===== {report['at']} =====\n{steps}\n\n{text}\n", "utf-8")
        with closing(open_db()) as db:
            learned = db.execute("select count(*) from studies where result is not null and at>=?", (started,)).fetchone()[0]
        report.update(ok=code == 0, batches=learned, message=text.strip()[-500:])
    save(HOME / "last-run.json", report)
    return report

"""Personal preference library. Run with: python -I -B -X utf8 judge.py [--home <folder>] <command>"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

if sys.version_info < (3, 10):
    raise SystemExit("需要 Python 3.10 或更高版本，当前是 " + sys.version.split()[0])
sys.path.insert(0, str(Path(__file__).resolve().parent))
from judgment import __version__, db as store  # noqa: E402

OLD_LIBRARY = store.adopt() if sys.argv[1:2] == ["install"] else None  # Before anything else remembers where data lives.
from judgment import hosts, reading, research, schedule  # noqa: E402
from judgment.db import HOME, SETTINGS, config, open_db, open_readable, save, summary  # noqa: E402
from judgment.native import FRAMEWORKS, home_of, installed  # noqa: E402
from judgment.scan import scan  # noqa: E402

READ_ONLY = {"atlas", "source", "revisions", "leads", "offers", "status"}


def install(db, a):
    cfg = config()
    tools = [a.framework] if a.framework != "auto" else installed()
    tools = [t for t in dict.fromkeys([*(cfg.get("tools") or ()), *tools]) if t in hosts.CONNECT]
    if a.endpoint:
        from judgment.local_decision import LocalDecision
        cfg["selector"] = {"endpoint": a.endpoint, "model": a.model, "timeout": 8.0}
        LocalDecision(cfg["selector"]).check()
    elif a.host:
        cfg.pop("selector", None)
    folders = [str(Path(d).expanduser().resolve()) for d in a.transcript_dir]
    cfg["transcript_dirs"] = list(dict.fromkeys([*(cfg.get("transcript_dirs") or ()), *folders]))
    known = cfg.setdefault("homes", {})
    for tool in tools:
        known[tool] = list(dict.fromkeys([*known.get(tool, ()), str(home_of(tool))]))
    cfg.pop("framework", None)
    save(SETTINGS, dict(cfg, enabled=cfg.get("enabled", True), tools=tools))

    todo = hosts.connect(tools)
    study = cfg.get("study")  # False once the user has chosen to go without. An upgrade keeps earlier choices.
    if a.no_schedule:
        if study:
            schedule.uninstall()
        save(SETTINGS, dict(config(), study=False))
    elif study is not False or a.at or a.runner or a.study_model:
        study = study or {}
        todo.append(schedule.install(a.at or study.get("at") or "09:20", a.runner or study.get("runner"),
                                     a.study_model or (study.get("model") if a.runner in (None, study.get("runner")) else None)))
    if not tools:
        todo.append(f"没有找到能自动接上的工具。把这条命令输出的一段话加进它的全局规则文件：{hosts.judge('rules')}")
    if OLD_LIBRARY:
        todo.append(f"这份技能里原来有一份旧偏好库，已改名保留。要合并进来就运行：{hosts.judge('merge', OLD_LIBRARY)}")
    found = scan(db)
    checks = hosts.check(tools)
    return {"ok": all(c["ok"] for c in checks) and not found["errors"], "library": str(HOME), "tools": tools, "checks": checks,
            "todo": [t for t in todo if t], **found, **brief(db), "start_with": research.suggest(db)}


def brief(db):
    s = summary(db)
    return {"scenes": s["scenes"], "cases": s["cases"], "waiting": s["records"].get("pending", 0),
            "older_history": s["records"].get("history", 0), "conversations": s["sessions"]}


def doctor(db):
    """Check everything, repair what can be repaired, and say what is left."""
    tools, repaired = hosts.connected(), []
    checks, todo = hosts.check(tools), []
    if not all(c["ok"] for c in checks):
        todo = hosts.connect(tools)
        again = hosts.check(tools)
        repaired = [b["name"] for a, b in zip(checks, again) if not a["ok"] and b["ok"]]
        checks = again
    study = config().get("study")
    if study and not schedule.exists():
        failed = schedule.install(study["at"], study["runner"], study.get("model"))
        todo += [failed] if failed else []
        repaired += [] if failed else ["每天整理"]
    if study:
        wrong = schedule.problem()
        checks.append({"name": "每天整理", "ok": not wrong, **({"problem": wrong} if wrong else {})})
    if "codex" in tools and not hosts._codex_approved():
        todo += hosts.connect(["codex"])
    if not config().get("enabled"):
        todo.append("提醒现在是暂停状态，运行 resume 恢复")
    (HOME / "hook-error.json").unlink(missing_ok=True)
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "repaired": repaired,
            "todo": list(dict.fromkeys(t for t in todo if t)), "library": str(HOME), **brief(db)}


def status(db):
    cfg = config()
    out = {"version": __version__, "enabled": cfg.get("enabled", False), "library": str(HOME), "tools": hosts.connected(), **brief(db)}
    if cfg.get("study"):
        out["daily"] = {k: cfg["study"].get(k) for k in ("at", "runner", "model")}
    for name, file in (("last_run", "last-run.json"), ("last_error", "hook-error.json")):
        if (HOME / file).is_file():
            out[name] = json.loads((HOME / file).read_text("utf-8"))
    return out


def run(db, a):
    cmd = a.command
    if cmd == "install":
        return install(db, a)
    if cmd == "doctor":
        return doctor(db)
    if cmd == "status":
        return status(db)
    if cmd in ("pause", "resume"):
        save(SETTINGS, dict(config(), enabled=cmd == "resume"))
        hosts.mention()
        return {"enabled": cmd == "resume"}
    if cmd == "scan":
        return {**scan(db, a.force), **brief(db)}
    if cmd == "next":
        if not a.event:
            scan(db)
        return research.issue(db, a.limit, a.event, a.sid, a.history)
    if cmd == "apply":
        data = sys.stdin.buffer.read() if a.file == "-" else Path(a.file).read_bytes()
        return research.apply(db, json.loads(data.decode("utf-8-sig")))
    if cmd == "requeue":
        return research.requeue(db)
    if cmd == "source":
        return research.source(db, a.key, a.images)
    if cmd == "atlas":
        return reading.read(db, a.keys, a.page) if a.keys else reading.scene_list(db)
    if cmd == "revisions":
        return [dict(r) for r in db.execute("select rev,scene,reason,datetime(at,'unixepoch','localtime') as at from revisions "
                                            "where scene=? order by rev desc", (a.scene,))]
    if cmd == "restore":
        return research.restore(db, a.scene, a.rev)
    if cmd == "remove":
        return research.remove(db, a.scene, a.case, [int(d) if d.isdigit() else d for d in a.detail], a.reason,
                               a.deactivate_scene, a.trash_orphan_assets)
    if cmd == "merge":
        return research.merge(db, a.folder)
    if cmd == "leads":
        return [dict(r) for r in db.execute("select id,at,memo from events where state='lead' order by at desc")]
    if cmd == "offers":
        return [dict(r) for r in db.execute("select datetime(at,'unixepoch','localtime') as time,route,selected,sent,elapsed "
                                            "from offers order by at desc limit 12")]


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    for name, text in (("status", "看状态"), ("doctor", "检查并自动修复"), ("uninstall", "断开所有工具，保留偏好库"), ("pause", "暂停提醒"),
                       ("resume", "恢复提醒"), ("leads", "列出待观察的线索"), ("offers", "最近的提醒记录"),
                       ("requeue", "放回没做完的批次"), ("rules", "输出一段全局规则，给没有钩子的工具用")):
        commands.add_parser(name, help=text)
    c = commands.add_parser("install", help="接上本机的 AI 工具，设好每天整理，并自检")
    c.add_argument("--framework", choices=("auto", *FRAMEWORKS), default="auto")
    c.add_argument("--transcript-dir", action="append", default=[])
    c.add_argument("--at", help="每天整理的时间，默认 09:20")
    c.add_argument("--runner", choices=schedule.RUNNERS, help="用哪个命令行工具整理")
    c.add_argument("--study-model", help="整理时用的模型，默认跟随工具设置")
    c.add_argument("--no-schedule", action="store_true")
    way = c.add_mutually_exclusive_group()
    way.add_argument("--endpoint")
    way.add_argument("--host", action="store_true")
    c.add_argument("--model", default="chinese-decision-2b")
    c = commands.add_parser("daily", help="每天整理一次，没有新内容就不启动 AI")
    c.add_argument("--print", action="store_true", help="只输出提示词")
    commands.add_parser("scan", help="读取新对话").add_argument("--force", action="store_true")
    c = commands.add_parser("next", help="取一批待整理的对话，新的在前")
    c.add_argument("--limit", type=int, default=24)
    c.add_argument("--sid", help="只看某个会话")
    c.add_argument("--event", help="只看某一条")
    c.add_argument("--history", action="store_true", help="连 30 天前的一起整理")
    commands.add_parser("apply", help="写入整理结果").add_argument("file")
    c = commands.add_parser("source", help="看某条记录的前后对话")
    c.add_argument("key")
    c.add_argument("--images", action="store_true", help="取出用户发的图片")
    c = commands.add_parser("atlas", help="看目录，或读场景和案例")
    c.add_argument("keys", nargs="*")
    c.add_argument("--page", type=int, default=1)
    c.add_argument("--rules", action="store_true", help=argparse.SUPPRESS)  # Older prompts still pass it.
    commands.add_parser("revisions", help="看场景的历史版本").add_argument("scene")
    c = commands.add_parser("restore", help="回滚场景，版本 0 表示停用")
    c.add_argument("scene")
    c.add_argument("rev", type=int)
    c = commands.add_parser("remove", help="删除案例或细则，可回滚")
    c.add_argument("scene")
    c.add_argument("--case", action="append", default=[])
    c.add_argument("--detail", action="append", default=[])
    c.add_argument("--reason", required=True)
    c.add_argument("--deactivate-scene", action="store_true")
    c.add_argument("--trash-orphan-assets", action="store_true")
    commands.add_parser("merge", help="把另一份偏好库合并进来").add_argument("folder")
    return p


def main():
    a = parser().parse_args()
    if a.command == "rules":
        return print(hosts.rules())
    if a.command == "daily":
        if a.print:
            return print(schedule.prompt())
        report = json.dumps(schedule.daily(), ensure_ascii=False)
        return print(report) if sys.stdout else None  # pythonw has no console.
    if a.command == "uninstall":
        cfg = config()
        problems = hosts.disconnect() if SETTINGS.exists() else []
        if cfg.get("study"):
            try:
                schedule.uninstall()
                cfg.pop("study")
            except (OSError, subprocess.SubprocessError) as e:
                problems.append(f"每天整理：{e}")
        if SETTINGS.exists():
            cfg.pop("enabled", None)
            save(SETTINGS, dict(cfg, tools=[]))
        return print(json.dumps({"uninstalled": not problems, **({"problems": problems} if problems else {}),
                                 "library_kept_at": str(HOME)}, ensure_ascii=False))
    try:
        with closing(open_readable() if a.command in READ_ONLY else open_db()) as db:
            value = run(db, a)
    except (ValueError, sqlite3.Error, OSError) as e:
        print(json.dumps({"error": str(e) or type(e).__name__}, ensure_ascii=False))
        raise SystemExit(1)
    print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

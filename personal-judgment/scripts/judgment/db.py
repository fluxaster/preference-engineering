"""One versioned library per user, shared by every installed copy and every tool."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
SHARED = Path.home() / ".personal-judgment"


if "--home" in sys.argv[:-1]:
    _at = sys.argv.index("--home")
    os.environ["PJ_HOME"] = sys.argv.pop(_at + 1)
    sys.argv.pop(_at)


def _home():
    """PJ_HOME or --home wins. A library left inside the skill by an older version keeps working until install moves it."""
    if os.environ.get("PJ_HOME"):
        return Path(os.environ["PJ_HOME"]).expanduser().resolve()
    inside = ROOT / "data"
    return inside if (inside / "judgments.sqlite").exists() else SHARED


HOME = _home()
# Schedulers and sandboxes drop environment variables, so a chosen folder travels inside every command.
WHERE = ("--home", str(HOME)) if os.environ.get("PJ_HOME") else ()
SETTINGS = HOME / "settings.json"


def adopt():
    """Move a library out of the skill folder, so upgrades and other tools keep it.

    Returns the folder of a second library that was set aside instead of being merged.
    """
    global HOME, SETTINGS
    if HOME != ROOT / "data":
        return None
    aside = None
    if (SHARED / "judgments.sqlite").exists():
        aside = ROOT / "data-old"
        HOME.rename(aside)
    else:
        SHARED.parent.mkdir(parents=True, exist_ok=True)
        if SHARED.exists():
            shutil.copytree(HOME, SHARED, dirs_exist_ok=True)
            HOME.rename(ROOT / "data-old")
        else:
            shutil.move(str(HOME), str(SHARED))
    HOME, SETTINGS = SHARED, SHARED / "settings.json"
    return aside
MARKER = "[personal-judgment/research-v2]"
SECRET = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|AIza|AKIA)[a-z0-9_\-]{12,}|"
    r"-----BEGIN [^-\n]*PRIVATE KEY|(?:api[_-]?key|password|secret|cookie|access[_-]?token|授权码|密码)"
    r"""[\s"']*[:=]\s*["']?[^\s"']{4,}|bearer\s+\S{8,}|https?://\S+[?&](?:sig|token|key|x-amz-signature)=)"""
)

# Tools cut long command output: Claude Code at 30,000 characters, Codex at roughly 10,000 tokens.
OUTPUT_CHARS = 9000 if any(k.startswith("CODEX_") and k != "CODEX_HOME" for k in os.environ) else 22000


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def config():
    return json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}


def save(path, obj):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    staging.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", "utf-8")
    staging.replace(path)


def stored(rel):
    """Records keep `data/...` paths wherever the library lives."""
    return (HOME / rel.replace("\\", "/").lstrip("/").removeprefix("data/")).resolve()


def open_readable():
    """Reading must also work inside a sandbox that cannot write to the library."""
    try:
        db = open_db()
        db.execute("select count(*) from revisions").fetchone()
        return db
    except (sqlite3.OperationalError, OSError):
        path = HOME / "judgments.sqlite"
        if not path.is_file():
            raise
        db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        db.row_factory = sqlite3.Row
        return db


def _reindex(db):
    """Version 2 also queued sub-agent chats, duplicates and very old turns. Rebuild the queue, keep everything studied."""
    with db:
        db.execute("begin immediate")
        if db.execute("pragma user_version").fetchone()[0] != 2:
            return  # Another process was faster.
        waiting = "state='pending' and id not in (select event from sources)"
        for (origin,) in db.execute(f"select distinct origin from events where {waiting}").fetchall():
            if Path(origin).is_file():
                db.execute(f"delete from events where origin=? and {waiting}", (origin,))
        db.execute("update events set state='history' where state='pending'")
        db.execute("delete from studies where result is null")
        db.execute("delete from files")
        db.execute("pragma user_version=3")


def open_db():
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(HOME / "judgments.sqlite", timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("pragma foreign_keys=on")
    if db.execute("pragma user_version").fetchone()[0] == 0:
        db.executescript("""
        pragma journal_mode=wal;
        begin immediate;
        create table if not exists files(path text primary key, stamp text, state text);
        create table if not exists events(
            id text primary key, sid text, origin text, pos integer, at text, workspace text,
            model text, message text, prior text, answer text, artifacts text, state text, memo text);
        create index if not exists queue on events(state,at,id);
        create index if not exists conversation on events(sid,pos);
        create table if not exists revisions(
            rev integer primary key, scene text, body text, at real, reason text);
        create index if not exists lookup on revisions(scene,rev);
        create table if not exists sources(
            item text, event text references events(id), primary key(item,event));
        create table if not exists studies(
            ticket text primary key, request text, result text, at real);
        create table if not exists windows(
            owner text primary key, recent text, cursor text, updated real);
        create table if not exists seen(
            owner text,item text,version text,sent real,primary key(owner,item));
        create table if not exists offers(
            at real, owner text, route text, selected text, sent text, elapsed integer);
        pragma user_version=3;
        commit;
        """)
    if db.execute("pragma user_version").fetchone()[0] == 2:
        _reindex(db)
    if db.execute("pragma user_version").fetchone()[0] != 3:
        raise ValueError("unsupported data version")
    return db


def catalog(db, model=None, archived=False):
    rows = db.execute("""select body from revisions where rev in
        (select max(rev) from revisions group by scene) order by rev""")
    for row in rows:
        e = json.loads(row[0])
        if not archived and e.get("inactive"):
            continue
        if model is not None and e.get("model_scope") and model not in e["model_scope"]:
            continue
        yield e


def publish(db, entry, reason):
    db.execute("insert into revisions(scene,body,at,reason) values(?,?,?,?)",
               (entry["id"], encode(entry), time.time(), reason))


def summary(db):
    items = list(catalog(db))
    return dict(scenes=len(items), cases=len({p["id"] for e in items for p in e["components"]
                                             if p["id"].startswith("case.")}),
                directions=len({e.get("direction") for e in items if e.get("direction")}),
                records=dict(db.execute("select state,count(*) from events group by state")),
                sessions=db.execute("select count(distinct sid) from events").fetchone()[0],
                projects=db.execute("select count(distinct workspace) from events where workspace!=''").fetchone()[0],
                files=dict(db.execute("select state,count(*) from files group by state")),
                version=db.execute("select coalesce(max(rev),0) from revisions").fetchone()[0],
                studies=db.execute("select count(*) from studies where result is not null").fetchone()[0],
                outstanding=db.execute("select count(*) from studies where result is null").fetchone()[0])

"""Re-read only changed transcripts. A prompt remains attributable after archive or compaction."""
from datetime import datetime, timedelta, timezone
import re
import sqlite3

from .db import MARKER, SECRET, digest, encode
from .native import discover, parse

RECENT_DAYS = 30
EDITED = "对话外改动："
PICTURES = "附图："
OWN = (MARKER, "[personal-judgment:daily]")
NOT_CONVERSATION = ("## Automation:", "<automation_context>")
NOT_A_REQUEST = (
    "<subagent_notification>",     "Task (from the session", "Background (from the session", "<task-notification", "<command-name>", "<local-command-",
    "<hook_prompt", "[external unsupported", "[Request interrupted", "This session is being continued",
    "The summarized conversation included Artifact", "<artifact-view-context", "## Scheduled automation",
    "# AGENTS.md instructions", "<environment_context>", "<permissions instructions>", "<turn_aborted>",
    "<collaboration_mode>", "<system-reminder>", "<app-context>")
LOCAL_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]:[\\/]|/(?:Users|home|mnt|tmp)/)[^<>|\n\r\"'()\[\]]{1,260}\.\w{1,8}\b")


def redact(text):
    return "[含敏感信息，正文留在原位置]" if SECRET.search(text) else text


def mentioned(kind, text):
    if kind == "image":
        return [PICTURES + text]
    if kind == "edited":
        return [EDITED + text]
    if kind == "file":
        return [text]
    return LOCAL_PATH.findall(re.sub(r"file:///+", "", text))


def index_turns(db, path, lines, cutoff=""):
    turn, last, count = None, "", 0
    for sid, pos, at, workspace, model, kind, text, uid in lines:
        if kind == "skip":
            return "excluded"
        if not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()
        if kind == "user":
            if any(mark in text[:350] for mark in OWN) or text.startswith(NOT_CONVERSATION):
                return "excluded"
            if text.startswith(NOT_A_REQUEST):
                continue
            text = re.sub(r"(?s)^<artifact-content-authored-by-others/>[^\n]*\n?", "", text).strip()
            if not text or text.startswith("The summarized conversation included Artifact"):
                continue
            if turn:
                persist(db, turn)
            key = "e." + digest([uid or ([at] if at and at.endswith("Z") and "." in at else [sid, at or pos]), text])[:24]
            state = "private" if SECRET.search(text) else "history" if at and at < cutoff else "pending"
            turn = dict(id=key, sid=sid, origin=str(path), pos=pos, at=at, workspace=workspace, model=model,
                        message=redact(text), prior=last[-2400:], answer="", artifacts=[], state=state)
            count += 1
            last = ""
        elif kind == "assistant":
            last = redact(text)
            if turn:
                turn["answer"] = last[:4000]
                turn["model"] = model or turn["model"]
        if turn:
            for item in mentioned(kind, text):
                item = re.sub(r"^file:///+", "", item)
                if (item not in turn["artifacts"] and len(turn["artifacts"]) < 32 and len(item) <= 450
                        and not SECRET.search(item)):
                    turn["artifacts"].append(item)
    if turn:
        persist(db, turn)
    return "indexed" if count else "no-user"


def persist(db, turn):
    db.execute("""insert into events values(:id,:sid,:origin,:pos,:at,:workspace,:model,:message,:prior,
               :answer,:artifacts,:state,'') on conflict(id) do update set
               origin=excluded.origin,pos=excluded.pos,model=excluded.model,answer=excluded.answer,
               artifacts=excluded.artifacts where events.sid=excluded.sid""",
               dict(turn, artifacts=encode(turn["artifacts"])))


def scan(db, force=False):
    """Index new turns. Anything older than RECENT_DAYS is kept as history and studied only on request."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    errors, changed = [], 0
    for path, metadata in discover():
        try:
            stat = path.stat()
            stamp = f"{stat.st_size}.{stat.st_mtime_ns}"
            if not force and db.execute("select 1 from files where path=? and stamp=?", (str(path), stamp)).fetchone():
                continue
            with db:
                db.execute("begin immediate")
                state = index_turns(db, path, parse(path, metadata), cutoff)
                db.execute("insert or replace into files values(?,?,?)", (str(path), stamp, state))
            changed += 1
        except sqlite3.OperationalError:
            raise  # The library itself is busy or full: not a problem of this one file.
        except (OSError, ValueError, sqlite3.Error, EOFError) as error:
            errors.append([str(path), type(error).__name__])
    return {"changed": changed, "errors": errors}

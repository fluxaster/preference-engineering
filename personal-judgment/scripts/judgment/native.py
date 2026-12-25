"""Find and read conversations from every supported tool on this machine.

- claude: Claude Code, projects/*/*.jsonl
- codex: Codex CLI, sessions/**/*.jsonl
- antigravity: brain transcripts under ~/.gemini
- generic: any JSONL folder listed in settings.json `transcript_dirs`

Parsers yield (session, position, time, workspace, model, kind, text, uid).
Kinds: user, assistant, file (touched by the assistant), edited (changed outside the chat),
image (number of pictures attached to the last user turn), skip (not a user conversation).
"""
from __future__ import annotations

from contextlib import closing, suppress
import json
import os
from pathlib import Path
import re
import sqlite3

from .db import config

FRAMEWORKS = ("claude", "codex", "antigravity", "generic")
DEFAULTS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude"), "codex": ("CODEX_HOME", ".codex"), "antigravity": ("", ".gemini")}
ANTIGRAVITY = ("antigravity", "antigravity-cli", "antigravity-ide")
PATH_KEYS = ("file_path", "path", "Path", "TargetFile", "AbsolutePath", "FilePath", "OutputPath", "notebook_path")
ONLY_PICTURES = "[只发了图片]"


def home_of(name):
    """The folder this tool uses right now."""
    env, default = DEFAULTS[name]
    return Path(os.environ[env]).expanduser() if env and os.environ.get(env) else Path.home() / default


def homes(name):
    """Every folder this tool is known to use, so a scheduled run sees what an interactive one does."""
    known = [home_of(name), Path.home() / DEFAULTS[name][1], *map(Path, (config().get("homes") or {}).get(name, ()))]
    return [p for p in dict.fromkeys(known) if p.is_dir()]


def installed():
    """Tools that have been used on this machine."""
    out = [n for n, sub in (("claude", "projects"), ("codex", "sessions")) if (home_of(n) / sub).is_dir()]
    if any((home_of("antigravity") / n / "brain").is_dir() for n in ANTIGRAVITY):
        out.append("antigravity")
    return out


def rows(path, needles=()):
    """Yield (line number, record). Lines without a needle are skipped unparsed: logs can run to gigabytes."""
    with path.open("rb") as lines:
        for i, line in enumerate(lines, 1):
            if needles and not any(n in line for n in needles):
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield i, r


def paths_in(args):
    return [args[k].strip() for k in PATH_KEYS if isinstance(args.get(k), str) and args[k].strip()]


def squeeze(text):
    return re.sub(r"\s+", "", text)


def picture_count(content):
    if not isinstance(content, list):
        return 0
    return sum(isinstance(b, dict) and b.get("type") in ("image", "input_image") for b in content)


def pictures(value):
    """Embedded pictures anywhere in a record, as (media type, base64)."""
    if isinstance(value, list):
        for v in value:
            yield from pictures(v)
    elif isinstance(value, dict):
        src, url = value.get("source"), value.get("image_url")
        url = url.get("url") if isinstance(url, dict) else url
        if value.get("type") == "image" and isinstance(src, dict) and isinstance(src.get("data"), str):
            yield str(src.get("media_type") or "image/png"), src["data"]
        elif isinstance(url, str) and url.startswith("data:image/") and ";base64," in url:
            head, data = url.split(";base64,", 1)
            yield head[5:], data
        else:
            for v in value.values():
                yield from pictures(v)


# --- Claude Code -----------------------------------------------------------

def _discover_claude():
    for home in homes("claude"):
        for path in sorted((home / "projects").glob("*/*.jsonl")):
            if not path.name.startswith("agent-"):
                yield path, ("claude", path.stem, "", False)


def _claude_text(content):
    if isinstance(content, str):
        return content.strip(), []
    texts, files = [], []
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
            files.extend(paths_in(block["input"]))
    return "\n".join(texts).strip(), files


def _parse_claude(path, metadata):
    sid, cwd, model = metadata[1], "", ""
    out, said, queued = [], set(), {}
    for i, r in rows(path, (b'"user"', b'"assistant"', b"queued_command", b"edited_text_file")):
        if r.get("isSidechain"):
            continue
        sid, cwd = str(r.get("sessionId") or sid), str(r.get("cwd") or cwd)
        ts, rtype = str(r.get("timestamp") or ""), r.get("type")
        msg = r.get("message") if isinstance(r.get("message"), dict) else {}

        def add(kind, text, uid=""):
            out.append((sid, i, ts, cwd, model, kind, text, uid))

        if rtype == "user" and not r.get("isMeta"):
            text, _ = _claude_text(msg.get("content"))
            images = picture_count(msg.get("content"))
            if (text or images) and not text.startswith("<command-"):
                add("user", text or ONLY_PICTURES, [sid, r.get("uuid") or i, ts])
                said.add(squeeze(text))
                if images:
                    add("image", str(images))
        elif rtype == "assistant":
            model = str(msg.get("model") or model)
            text, files = _claude_text(msg.get("content"))
            if text:
                add("assistant", text)
            for f in files:
                add("file", f)
        elif rtype == "attachment" and isinstance(r.get("attachment"), dict):
            a = r["attachment"]
            if a.get("type") == "queued_command" and a.get("commandMode") == "prompt":
                # Typed while Claude was working: often a correction, and often stored nowhere else.
                origin = a.get("origin") if isinstance(a.get("origin"), dict) else {}
                text, _ = _claude_text(a.get("prompt"))
                if text and origin.get("kind", "human") == "human":
                    queued[len(out)] = squeeze(text)
                    add("user", text, [sid, a.get("source_uuid") or r.get("uuid") or i, ts])
            elif a.get("type") == "edited_text_file" and isinstance(a.get("filename"), str):
                add("edited", a["filename"])
    everything = "\n".join(said)
    for n, row in enumerate(out):
        text = queued.get(n)
        if text and (text in said or (len(text) > 12 and text[:60] in everything)):
            continue
        yield row


# --- Codex CLI -------------------------------------------------------------

def _discover_codex():
    for home in homes("codex"):
        for path in sorted((home / "sessions").rglob("*.jsonl")):
            yield path, ("codex", path.stem, "", False)


def _codex_text(content):
    if isinstance(content, str):
        return content.strip()
    parts = []
    for item in content if isinstance(content, list) else ():
        if isinstance(item, dict):
            t = item.get("text") or item.get("input_text") or item.get("output_text")
            if isinstance(t, str) and t.strip():
                parts.append(t.strip())
    return "\n".join(parts).strip()


def _parse_codex(path, metadata):
    sid, cwd, model = metadata[1], "", ""
    out, events, structured = [], [], False
    for i, r in rows(path):
        p = r.get("payload") if isinstance(r.get("payload"), dict) else {}
        ts, rtype, ptype = str(r.get("timestamp") or ""), r.get("type"), p.get("type")

        def add(kind, text, uid="", to=out):
            to.append((sid, i, ts, cwd, model, kind, text, uid))

        if rtype == "session_meta":
            if isinstance(p.get("source"), dict) and "subagent" in p["source"]:
                yield sid, 0, "", "", "", "skip", "skip", ""
                return
            sid = str(p.get("id") or sid)
        if rtype in ("session_meta", "turn_context"):
            cwd, model = str(p.get("cwd") or cwd), str(p.get("model") or model)
        elif rtype == "event_msg" and ptype in ("user_message", "agent_message") and isinstance(p.get("message"), str):
            if ptype == "user_message":
                add("user", p["message"], [sid, i, ts], events)
            else:
                add("assistant", p["message"], "", events)
        elif rtype == "response_item" and p.get("role") in ("user", "assistant"):
            text = _codex_text(p.get("content"))
            if p["role"] == "assistant":
                if text:
                    add("assistant", text)
                continue
            images = picture_count(p.get("content"))
            if text or images:
                structured = True
                add("user", text or ONLY_PICTURES, [sid, i, ts])
                if images:
                    add("image", str(images))
        elif rtype == "response_item" and ptype in ("function_call", "custom_tool_call"):
            args = p.get("arguments") or p.get("input") or ""
            if isinstance(args, str):
                for f in re.findall(r'"(?:%s)"\s*:\s*"([^"]+)"' % "|".join(PATH_KEYS), args):
                    add("file", f)
                for f in re.findall(r"^\*\*\* (?:Update|Add) File: (.+?)\s*$", args.replace("\\n", "\n"), re.M):
                    add("file", f)
    # Some versions log every message twice. Keep one copy.
    yield from (out if structured else sorted(out + events, key=lambda row: row[1]))


# --- Antigravity -----------------------------------------------------------

def _discover_antigravity():
    for profile in homes("antigravity"):
        for name in ANTIGRAVITY:
            base = profile / name
            summary, info = base / "conversation_summaries.db", {}
            if summary.is_file():
                # Transcripts also work without the optional index, e.g. while it is being rebuilt.
                with suppress(sqlite3.Error), closing(sqlite3.connect(summary.as_uri() + "?mode=ro", uri=True)) as db:
                    for sid, paths, parent, depth in db.execute(
                        "select conversation_id, workspace_uris, parent_conversation_id, nesting_depth from conversation_summaries"
                    ):
                        info[sid] = (str(paths or ""), bool(parent or depth))
            for logs in sorted((base / "brain").glob("*/.system_generated/logs")):
                sid = logs.parents[1].name
                for file in ("transcript_full.jsonl", "transcript.jsonl"):
                    if (logs / file).is_file():
                        yield logs / file, ("antigravity", sid, *info.get(sid, ("", False)))
                        break


def _parse_antigravity(path, metadata):
    _, sid, cwd, nested = metadata
    if nested:
        yield sid, 0, "", "", "", "skip", "skip", ""
        return
    model = ""
    for i, r in rows(path):
        kind, content = r.get("type"), r.get("content") or ""
        ts = str(r.get("created_at") or "")
        model = str(r.get("model") or model)
        if kind == "USER_INPUT":
            match = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", content, re.S)
            if match:
                content = match[1]
            else:
                content = content.split("<ADDITIONAL_METADATA>")[0]
                if content.lstrip().startswith("<") and not content.lstrip().startswith("<send_user_message_question_reply>"):
                    continue
            yield sid, i, ts, cwd, model, "user", content, [sid, r.get("step_index", i), ts]
        elif kind == "PLANNER_RESPONSE":
            if content:
                yield sid, i, ts, cwd, model, "assistant", content, ""
            for call in r.get("tool_calls") or ():
                if isinstance(call.get("args"), dict):
                    for f in paths_in(call["args"]):
                        yield sid, i, ts, cwd, model, "file", f, ""


# --- Any other tool --------------------------------------------------------

def _discover_generic():
    for raw in config().get("transcript_dirs") or ():
        base = Path(raw).expanduser()
        if base.is_dir():
            for path in sorted(base.rglob("*.jsonl")):
                yield path, ("generic", path.stem, "", False)


def _parse_generic(path, metadata):
    for i, r in rows(path):
        sid = str(r.get("session_id") or r.get("sid") or metadata[1])
        ts = str(r.get("timestamp") or r.get("created_at") or "")
        cwd, model = str(r.get("workspace") or r.get("cwd") or ""), str(r.get("model") or "")
        role, content = r.get("role"), r.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            yield sid, i, ts, cwd, model, role, content.strip(), [sid, i, ts] if role == "user" else ""
        for f in r.get("files") or ():
            if isinstance(f, str) and f.strip():
                yield sid, i, ts, cwd, model, "file", f.strip(), ""


def discover():
    for find in (_discover_claude, _discover_codex, _discover_antigravity, _discover_generic):
        yield from find()


def parse(path, metadata):
    return {"claude": _parse_claude, "codex": _parse_codex, "antigravity": _parse_antigravity,
            "generic": _parse_generic}[metadata[0]](path, metadata)

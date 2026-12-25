"""Single hook entry point for Claude Code, Codex, PreInvocation hosts and plain JSON callers."""
import json
import os
from pathlib import Path
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _first_step(transcript_path):
    path = Path(transcript_path or "")
    if not path.is_absolute() or path.name != "transcript.jsonl":
        return None
    try:
        with path.open("rb") as f:
            n = json.loads(f.readline(65536)).get("step_index")
            return n if type(n) is int else None
    except (OSError, ValueError, AttributeError):
        return None


def dispatch(event):
    from judgment.delivery import offer
    from judgment.hosts import READY

    if not isinstance(event, dict):
        return {}
    if event.get("self_test"):
        return {"ok": READY}
    if os.environ.get("PJ_STUDY"):  # The study run must not receive the library it is editing.
        return {}

    name, model = event.get("hook_event_name"), event.get("model") or ""
    if name in ("UserPromptSubmit", "SessionStart"):
        sid = event.get("session_id") or ""
        if name == "SessionStart":
            text = offer(sid, "", model, compact=True) if event.get("source") == "compact" else ""
        else:
            text = offer(sid, event.get("prompt") or "", model)
        out = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}} if text else {}
        failed = last_failure() if name == "UserPromptSubmit" else ""
        return {**out, "systemMessage": failed} if failed else out

    if event.get("hookEventName") == "PreInvocation":
        sid = event.get("conversationId")
        if event.get("error") or event.get("rootConversationId") not in ("", None, sid):
            return {}
        n = event.get("initialNumSteps")
        cursor = [_first_step(event.get("transcriptPath")), n if type(n) is int else None]
        text = offer(sid, event.get("lastUserInput"), event.get("modelName"), cursor=cursor,
                     continuation=bool(event.get("invocationNum")))
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]} if text else {}

    sid = event.get("session_id") or event.get("conversation_id") or ""
    prompt = event.get("prompt") or event.get("user_input") or ""
    text = offer(sid, prompt, model) if sid and prompt else ""
    return {"additionalContext": text} if text else {}


def last_failure():
    """A daily study that did not finish is mentioned once, in the next conversation."""
    from judgment.db import HOME, config, save
    file = HOME / "last-run.json"
    if not file.is_file() or not config().get("enabled"):
        return ""
    run = json.loads(file.read_text("utf-8"))
    if run.get("ok") or run.get("told"):
        return ""
    save(file, dict(run, told=True))
    return f"上次的偏好整理没有完成：{str(run.get('message'))[-200:]}"


def complain(event, exc):
    """Tell the user once a day instead of failing silently forever."""
    from judgment.db import HOME
    from judgment.hosts import judge
    print("personal-judgment:", type(exc).__name__, exc, file=sys.stderr)
    note = HOME / "hook-error.json"
    try:
        if note.is_file() and time.time() - note.stat().st_mtime < 86400:
            return {}
        note.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "error": f"{type(exc).__name__}: {exc}"}), "utf-8")
    except OSError:
        return {}
    if event.get("hook_event_name") != "UserPromptSubmit":
        return {}
    return {"systemMessage": f"偏好库这次没有读取成功。让 AI 运行 {judge('doctor')} 可以自动修复。"}


if __name__ == "__main__":
    event = {}
    try:
        raw = sys.stdin.buffer.read(8 * 1024 * 1024)
        event = json.loads(raw) if raw.strip() else {}
        out = dispatch(event)
    except Exception as exc:
        try:
            out = complain(event if isinstance(event, dict) else {}, exc)
        except Exception:
            out = {}
    print(json.dumps(out))  # ASCII only: some Windows shells re-encode the output.

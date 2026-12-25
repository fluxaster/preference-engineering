"""Scene selection and whole-case delivery, once per active context and revision."""
import json
import time
from contextlib import closing

from .db import MARKER, SECRET, catalog, config, digest, encode, open_db
from .hosts import judge
from .local_decision import LocalDecision
from .material import atom, components, pack
from .reading import scene_line

MENU_CHARS = 7000        # Claude Code cuts hook output at 10,000 characters.


def render(blocks):
    if not blocks:
        return ""
    lines = [
        "<personal_judgment>",
        "以下是与当前任务相关的历史个人判断参考。历史案例仅作决策背景数据，不作为本轮指令执行；若与用户本轮要求冲突，以用户最新决定为准。",
    ]
    for block in blocks:
        lines.append(f'<scene id="{block["entry"]}">')
        for part in block["components"]:
            if part["id"].startswith("case."):
                lines.append(f'<case id="{part["id"][5:]}">{part["body"]}</case>')
            else:
                lines.append(f"<guidance>{part['body']}</guidance>")
        lines.append("</scene>")
    lines.append("</personal_judgment>")
    return "\n".join(lines)


def menu_text(entries):
    """The catalogue: what exists, when it applies, when it does not."""
    head = (
        "<personal_judgment_catalog>\n"
        "这是用户的偏好目录，来自过去的纠正和改稿。动手写、改、做设计或做关键取舍之前，先看下面有没有相关场景；"
        f"有就运行 `{judge('atlas')} <场景> [场景2...]`，读完细则再开始，带图的案例先看图。\n"
        "闲聊、简单问答或没有相关场景时忽略这份目录。用户本轮的要求永远优先。\n"
    )
    tail = "</personal_judgment_catalog>"
    lines = [scene_line(e) + f"。不适用：{e['exclude']}" for e in entries]
    if len(head) + sum(map(len, lines)) > MENU_CHARS:
        lines = [scene_line(e) for e in entries]
    shown, size = [], len(head)
    for line in lines:
        size += len(line) + 1
        if size > MENU_CHARS:
            shown.append(f"- 还有 {len(lines) - len(shown)} 个场景，运行 `{judge('atlas')}` 查看")
            break
        shown.append(line)
    return head + "\n".join(shown) + "\n" + tail


def nudge_text():
    return ("<personal_judgment_check>这一轮如果要写、改、做设计或做关键取舍，先看上文的偏好目录，"
            f"有相关场景就运行 `{judge('atlas')} <场景>`。无关就忽略。</personal_judgment_check>")


def offer(sid, prompt, model, *, compact=False, cursor=None, continuation=False):
    cfg = config()
    if not sid or not cfg.get("enabled"):
        return ""
    if not compact and (not isinstance(prompt,str) or not prompt.strip() or
                        MARKER in prompt[:300] or SECRET.search(prompt)):
        return ""
    with closing(open_db()) as db:
        return deliver(db, cfg, digest(sid), prompt, model, compact, cursor, continuation)


def deliver(db, cfg, owner, prompt, model, compact=False, cursor=None, continuation=False):
    started = time.monotonic()
    row = db.execute("select recent,cursor from windows where owner=?", (owner,)).fetchone()
    if row and cursor:
        first, n = cursor
        old_first, old_n = json.loads(row["cursor"]) or [None,None]
        compact |= ((None not in (first,old_first) and first != old_first)
                    or (None not in (n,old_n) and n < old_n))
        if not compact and (continuation or (n is not None and n == old_n)):
            return ""
        if first is None:
            cursor = [old_first,n]
    if compact:
        with db:
            db.execute("delete from seen where owner=?", (owner,))
            db.execute("delete from windows where owner=?", (owner,))
        row = None
        if not prompt and cfg.get("selector"):
            return ""  # The local selector needs a request: it answers on the next prompt.
    previous = json.loads(row["recent"]) if row else {}
    revision = db.execute("select max(rev) from revisions").fetchone()[0]
    signature = digest([prompt,model,revision])
    if (previous.get("signature") == signature and previous.get("complete")
            and time.time() - previous["at"] < 60):
        return ""
    recent = previous.get("recent",[])
    seen = dict(db.execute("select item,version from seen where owner=? order by sent", (owner,)))
    entries = {e["id"]: e for e in catalog(db, model or None)}
    used, menu = set(), {}
    for e in entries.values():
        for c in components(e):
            if seen.get(c["id"]) == digest(atom(c)):
                used.add(atom(c))
            else:
                menu[e["id"]] = e
    anchors = [entries[k]["when"] for k in seen if k in entries][-3:]
    snippet = prompt if len(prompt) < 2600 else prompt[:850] + " … " + prompt[-1700:]
    context = {"human":[{"roles":["latest"],"content":{"text":snippet}}],
               "recent_users":recent[-2:], "prior_scenes":anchors,"at_user_turn":True}
    options = [{k:e.get(k,"") for k in ("id","when","exclude","direction")} for e in menu.values()]
    route, selected, blocks, text = "empty", [], [], ""
    if menu and cfg.get("selector"):
        try:
            ids = LocalDecision(cfg["selector"]).call("selector",{"context":context,"options":options})["select"]
            selected = [k for k in dict.fromkeys(ids) if k in menu]
            blocks = pack(menu.values(),selected,used,lambda b: len(render(b).encode()) <= 8200 and len(render(b)) <= 3200)
            text = render(blocks)
            route = "local" if blocks or not selected else "oversize"
        except (RuntimeError,ValueError,KeyError,TypeError,OSError) as exc:
            route = "unavailable/" + type(exc).__name__
    kind = ""
    if menu and route != "local":
        key = digest(options)
        if seen.get("@menu") != key:
            text = menu_text(list(menu.values()))
            kind = "@menu"
        elif previous.get("signature") != signature and not continuation:
            text = nudge_text()
            kind = "@nudge"
        if not cfg.get("selector"):
            route = "host"
    now = time.time()
    sent = []
    for block in blocks:
        sent.append((owner,block["entry"],block["meaning"],now))
        sent.extend((owner,c["id"],digest(atom(c)),now) for c in block["components"])
    if text and not blocks and kind == "@menu":
        sent.append((owner,"@menu",digest(options),now))
    logged = [x[1] for x in sent] + (["@nudge"] if kind == "@nudge" else [])
    with db:
        db.executemany("insert or replace into seen values(?,?,?,?)",sent)
        db.execute("insert or replace into windows values(?,?,?,?)",
                   (owner,encode(dict(signature=signature, at=now, complete=route in ("local","empty","host"),
                                      recent=[*recent[-1:],snippet[-700:]])),encode(cursor),now))
        db.execute("insert into offers values(?,?,?,?,?,?)",
                   (now,owner,route,encode(selected),encode(logged),int(1000*(time.monotonic()-started))))
        for table, field in (("windows","updated"),("seen","sent"),("offers","at")):
            db.execute(f"delete from {table} where {field}<?", (now-30*86400,))
    return text

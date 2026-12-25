"""The host studies choices. Transactions preserve provenance and reject incomplete batches."""
import base64
from contextlib import closing
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time

from .db import HOME, OUTPUT_CHARS, SECRET, catalog, digest, encode, publish, stored, summary
from .native import pictures
from .scan import EDITED, PICTURES

ASSET_KINDS = ("before", "after", "comparison", "positive_negative_board", "reference")
BELIEF_STATUSES = ("active", "provisional", "superseded", "retracted")
TRASH = Path(os.environ.get("PJ_TRASH_DIR") or (HOME / "trash-assets"))
LEASE = 2 * 3600          # An unfinished batch returns to the queue after this long.
CORRECTION = re.compile("不要|不对|不行|别|改|太|怎么|错|重新|丑|又|还是|wrong|don't|instead|too ", re.I)


# --- Pictures --------------------------------------------------------------

def case_assets(component):
    raw = component.get("assets")
    if raw is None:
        raw = (component.get("judgment") or {}).get("assets")
    out = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            rel = item["path"].replace("\\", "/").lstrip("/")
            path = stored(rel)
            out.append({"path": path.as_posix(), "rel_path": rel, "kind": item.get("kind") or "reference",
                        "caption": item.get("caption") or "", "exists": path.is_file()})
    return out


def scene_asset_count(entry):
    return sum(len(case_assets(c)) for c in entry.get("components", ()))


def file_name(name, data):
    """The content is part of the name, so two pictures never share a file."""
    path, mark = Path(name), "_" + hashlib.sha256(data).hexdigest()[:8]
    return path.name if path.stem.endswith(mark) else path.stem + mark + path.suffix


def keep_assets(raw, scene, copies):
    """Accept a picture from anywhere on disk and plan a copy, so records never point at temporary folders."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError("assets must be a list of at most 8 items")
    root, out = (HOME / "assets").resolve(), []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
            raise ValueError("asset path required")
        given = item["path"].strip().replace("\\", "/")
        inside = given.startswith("data/assets/")
        source = stored(given) if inside else Path(given).expanduser()
        if inside and not source.is_relative_to(root):
            raise ValueError("asset path must live under data/assets/: " + given)
        if (not inside and not source.is_absolute()) or source.is_symlink() or not source.is_file():
            raise ValueError("asset file missing or invalid: " + given)
        kind = item.get("kind") or "reference"
        if kind not in ASSET_KINDS:
            raise ValueError("invalid asset kind: " + str(kind))
        caption = field(item, "caption", 400)
        if not source.resolve().is_relative_to(root):
            if source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                raise ValueError("asset must be a picture: " + given)
            data = source.read_bytes()
            source = root / scene / file_name(source.name, data)
            copies[source] = data
        rel = "data/assets/" + source.resolve().relative_to(root).as_posix()
        out.append({"path": rel, "kind": kind, "caption": caption})
    return out


def trash_unused_assets(db, paths):
    used = {a["rel_path"] for e in catalog(db) for c in e.get("components", ()) for a in case_assets(c)}
    root, moved, stamp = (HOME / "assets").resolve(), [], time.strftime("%Y%m%d_%H%M%S")
    for rel in sorted(set(paths) - used):
        source = stored(rel)
        if source.is_relative_to(root) and source.is_file() and not source.is_symlink():
            target = TRASH / stamp / source.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            moved.append({"from": rel, "to": target.as_posix()})
    return moved


def bring_back_assets(entry):
    """A rollback restores pictures too. Returns the ones that are really gone."""
    root, lost = (HOME / "assets").resolve(), []
    for c in entry.get("components", ()):
        for a in case_assets(c):
            path = stored(a["rel_path"])
            if a["exists"] or not path.is_relative_to(root):
                continue
            copies = sorted(TRASH.glob("*/" + glob.escape(path.relative_to(root).as_posix()))) or sorted(TRASH.glob("*_" + glob.escape(path.name)))
            if copies:
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copies[-1], path)
            else:
                lost.append(a["rel_path"])
    return lost


# --- Conversations ---------------------------------------------------------

def fetch(db, key):
    row = db.execute("select * from events where id=?", (key,)).fetchone()
    if not row:
        raise ValueError("unknown event " + key)
    return dict(row, artifacts=json.loads(row["artifacts"]))


def source(db, key, images=False):
    """The turns around an event, optionally with the pictures the user sent. A case shows the events it came from."""
    if key.startswith("case."):
        refs = [r[0] for r in db.execute("select event from sources where item=?", (key,))]
        if not refs:
            raise ValueError("unknown case, or its conversation is not on this machine")
        return {ref: source(db, ref, images) for ref in refs[:5]}
    if not key.startswith("e."):
        index = HOME / "prior-index.json"
        for e in json.loads(index.read_text("utf-8"))["events"] if index.is_file() else ():
            if e["key"] == key:
                return {"prior": e, "native": [r[0] for r in db.execute("select id from events where memo=?", (key,))]}
        raise ValueError("unknown source")
    e = fetch(db, key)
    ids = [r[0] for r in db.execute("select id from events where sid=? order by pos", (e["sid"],))]
    i = ids.index(key)
    turns = [fetch(db, k) for k in ids[max(0, i - 2):i + 3]]
    if images:
        for turn in turns:
            if any(a.startswith(PICTURES) for a in turn["artifacts"]):
                turn["images"] = extract_images(turn)
    return turns


def extract_images(event):
    path = Path(event["origin"])
    if not path.is_file():
        return []
    with path.open("rb") as lines:
        for i, line in enumerate(lines, 1):
            if i == event["pos"]:
                break
        else:
            return []
    folder, out = HOME / "cache", []
    folder.mkdir(parents=True, exist_ok=True)
    for n, (kind, data) in enumerate(pictures(json.loads(line)), 1):
        suffix = re.sub(r"[^a-z0-9]", "", kind.rsplit("/", 1)[-1].lower())[:5] or "png"
        target = folder / f"{event['id'][2:]}_{n}.{suffix}"
        target.write_bytes(base64.b64decode(data))
        out.append(target.as_posix())
    return out


def clip(text, head, tail=0):
    if len(text) <= head + tail + 20:
        return text
    return text[:head] + " …略… " + (text[-tail:] if tail else "")


def versions(db):
    return dict(db.execute("select scene,max(rev) from revisions group by scene"))


def depends_on_version(change):
    """Whole rewrites and rule numbers only make sense for the scene as it was when it was read."""
    numbered = [*(change.get("details_remove") or ()), *(x.get("match") for x in change.get("details_replace") or () if isinstance(x, dict))]
    return change.get("action") in ("revise", "replace") or any(isinstance(x, int) for x in numbered)


def request_ids(request, name):
    """Ids in a stored batch. Older versions stored whole events."""
    return {e["id"] if isinstance(e, dict) else e for e in request.get(name, ())}


def issue(db, limit=24, focus=None, sid=None, history=False):
    """Hand out the newest unstudied conversations. Nothing here can block a later request."""
    if not 1 <= limit <= 100:
        raise ValueError("batch limit must be 1..100")
    now = time.time()
    with db:
        db.execute("begin immediate")
        db.execute("delete from studies where result is null and at<?", (now - LEASE,))
        busy = set()
        for row in db.execute("select request from studies where result is null"):
            busy |= request_ids(json.loads(row[0]), "events")
        if focus:
            fetch(db, focus)
            where, params = "id=? and state!='private'", [focus]
        else:
            states = "('pending','history')" if sid or history else "('pending')"
            where, params = "state in " + states, []
            if sid:
                exact = db.execute("select 1 from events where sid=?", (sid,)).fetchone()
                where += " and sid=?" if exact else " and instr(lower(sid), lower(?))=1"
                params.append(sid)
        matching = db.execute(f"select id,sid,pos,at from events where {where}", params).fetchall()
        found = [r for r in matching if r["id"] not in busy]
        latest = {}
        for r in found:
            latest[r["sid"]] = max(latest.get(r["sid"], ""), r["at"] or "")
        found.sort(key=lambda r: -r["pos"])
        found.sort(key=lambda r: (latest[r["sid"]], r["sid"]), reverse=True)

        sessions, ids, size = {}, [], 0
        for r in found[:limit]:
            e = fetch(db, r["id"])
            item = {"id": e["id"], "at": e["at"], "before": clip(e["prior"], 0, 500),
                    "user": clip(e["message"], 2200, 800), "reply": clip(e["answer"], 500)}
            files = [a for a in e["artifacts"] if not a.startswith((EDITED, PICTURES))][:8]
            edited = [a[len(EDITED):] for a in e["artifacts"] if a.startswith(EDITED)][:8]
            images = [a[len(PICTURES):] for a in e["artifacts"] if a.startswith(PICTURES)]
            item.update({k: v for k, v in (("files", files), ("edited_outside_chat", edited),
                                           ("pictures", images and images[0])) if v})
            sid = e["sid"]
            group = {"session": sid, "origin": e["origin"], "workspace": e["workspace"], "model": e["model"], "events": []}
            size += len(encode(item)) + (0 if sid in sessions else len(encode(group)))
            if ids and size > OUTPUT_CHARS * 0.7:
                break
            ids.append(e["id"])
            sessions.setdefault(sid, group)["events"].insert(0, item)  # Newest picked first, read in conversation order.
        if not ids:
            return {"sessions": [], "remaining": 0, "message": "没有待整理的对话" if not matching else
                    "这些对话已经在另一批里，还没有提交。确认没有别的整理正在进行，就运行 requeue 放回来，再运行 next"}

        leads = [{"id": r["id"], "memo": clip(r["memo"], 160)}
                 for r in db.execute("select id,memo from events where state='lead' order by at desc limit 20")]
        ticket = digest([ids, now])
        db.execute("insert into studies values(?,?,null,?)",
                   (ticket, encode({"events": ids, "leads": [x["id"] for x in leads], "scenes": versions(db)}), now))
        return {"ticket": ticket, "remaining": len(found) - len(ids), "data_dir": HOME.as_posix(),
                "sessions": list(sessions.values()),
                "scenes": [{"id": e["id"], "when": e["when"], "exclude": e["exclude"], "cases": len(e["components"])}
                           for e in catalog(db)],
                "leads": leads}


def suggest(db, limit=3):
    """Recent conversations with the most corrections: the best place to start an empty library."""
    groups = {}
    for r in db.execute("select sid,at,message,workspace from events where state='pending' order by sid,pos"):
        g = groups.setdefault(r["sid"], {"session": r["sid"], "about": clip(r["message"].replace("\n", " "), 40),
                                         "workspace": Path(r["workspace"]).name, "turns": 0, "corrections": 0, "last": ""})
        g["turns"] += 1
        g["corrections"] += bool(CORRECTION.search(r["message"][:200]))
        g["last"] = max(g["last"], (r["at"] or "")[:10])
    ranked = sorted((g for g in groups.values() if g["corrections"]), key=lambda g: g["corrections"], reverse=True)
    return ranked[:limit]


# --- Cases -----------------------------------------------------------------

def compact_case(c):
    c = {k: v.rstrip("。；;") if isinstance(v, str) and k not in ("user_quote", "spec", "anti_patterns", "transfer", "exception", "suppress_when")
         else v for k, v in c.items()}
    lines = [f"情境：{c['before']}；取舍：{c['choice']}（结果：{c['outcome']}）。"]
    if c.get("user_quote"):
        lines.append(f"原话：「{c['user_quote']}」")
    scene = [label + c[k] for k, label in (("target", "对象："), ("before_state", "改前："), ("after_state", "改后：")) if c.get(k)]
    if scene:
        lines.append("现场：" + "；".join(scene) + "。")
    lines.append(f"原则：{c['preference']}（适用：{c['when']}）。")
    if c.get("spec"):
        lines.append("具体做法：" + c["spec"])
    if c.get("anti_patterns"):
        lines.append("常见错法：" + c["anti_patterns"])
    lines.append(f"用到新任务：{c['transfer']} 例外：{c['exception']}")
    lines.append("不要用在：" + "；".join(filter(None, (c["exclude"], c.get("suppress_when")))))
    return "\n".join(lines)


def field(obj, key, length=800):
    s = obj.get(key)
    if not isinstance(s, str) or not s.strip():
        raise ValueError(f"field {key} is required")
    if len(s) > length:
        raise ValueError(f"field {key} has {len(s)} characters, limit {length}")
    return s.strip()


def optional_field(obj, key, length=1000):
    return "" if obj.get(key) in (None, "") else field(obj, key, length)


def match_detail_index(details, selector):
    if isinstance(selector, int):  # Counted from 1, the way atlas prints them.
        if 1 <= selector <= len(details):
            return selector - 1
        raise ValueError(f"detail index out of range: {selector}")
    if not isinstance(selector, str) or not selector.strip():
        raise ValueError("invalid detail selector")
    needle = selector.strip()
    hits = [i for i, d in enumerate(details) if d == needle] or [i for i, d in enumerate(details) if needle in d]
    if len(hits) != 1:
        raise ValueError(("detail not found: " if not hits else "ambiguous detail selector (matched multiple): ") + needle[:80])
    return hits[0]


def apply_detail_replacements(details, replacements):
    if not isinstance(replacements, list) or any(not isinstance(x, dict) for x in replacements):
        raise ValueError("details_replace must be a list of objects")
    updated = list(details)
    for item in replacements:
        updated[match_detail_index(updated, item.get("match"))] = field(item, "new", 1000)
    return updated


def principle(c):
    payload = f"{c['preference']}（边界：{c['exception']}）"
    return dict(direction=c["direction"], preference=c["preference"], exception=c["exception"], payload=payload,
                short_payload=c["preference"], meaning=digest(payload))


def carries(parts, entry):
    """True when the scene's main principle was taken from one of these cases."""
    return any((p.get("judgment") or {}).get("preference") == entry["preference"] for p in parts)


def alive(parts):
    return [p for p in parts if (p.get("judgment") or {}).get("status") not in ("superseded", "retracted")]


def repick(entry):
    """The main principle must not outlive the case or rule it came from."""
    candidates = (p for p in alive(entry["components"]) if p.get("judgment"))
    rest = max(candidates, key=lambda p: p.get("at", ""), default={}).get("judgment")
    if rest or entry["details"]:
        entry.update(principle(rest or dict(entry, preference=entry["details"][0], exception="无")))


def emptied(entry):
    """Nothing left in it: the scene may start again, unlike one the user switched off."""
    return entry.get("inactive") and not alive(entry.get("components", ())) and not entry.get("details")


def apply_removal(db, raw, allowed, existing):
    key, reason = field(raw, "scene", 64), field(raw, "reason", 500)
    prior = existing.get(key)
    if not prior or prior.get("inactive"):
        raise ValueError("cannot remove from missing or inactive scene: " + key)
    if not set(raw.get("refs") or ()).issubset(allowed):
        raise ValueError("removal refs outside reviewed material")
    case_ids, details_remove = raw.get("case_ids") or [], raw.get("details_remove") or []
    deactivate = bool(raw.get("deactivate_scene", False))
    if not isinstance(case_ids, list) or not isinstance(details_remove, list):
        raise ValueError("case_ids and details_remove must be lists")
    if not case_ids and not details_remove and not deactivate:
        raise ValueError("removal requires case_ids, details_remove, or deactivate_scene")
    missing = set(case_ids) - {c["id"] for c in prior.get("components", ())}
    if missing:
        raise ValueError("unknown case_ids for scene " + key + ": " + ", ".join(sorted(missing)))
    details = list(prior.get("details", ()))
    spots = sorted({match_detail_index(details, s) for s in details_remove}, reverse=True)
    removed = [details.pop(i) for i in spots][::-1]
    kept = [c for c in prior.get("components", ()) if c["id"] not in case_ids]
    entry = dict(prior, components=kept, details=details)
    gone = [c for c in prior.get("components", ()) if c["id"] in case_ids]
    if (carries(gone, prior) or prior["preference"] in removed) and not carries(alive(kept), prior):
        repick(entry)
    if deactivate or not alive(kept) and not details:
        entry["inactive"] = True
    publish(db, entry, "remove: " + reason)
    existing[key] = entry
    return {"scene": key, "removed_cases": list(case_ids), "removed_details": removed, "deactivated": bool(entry.get("inactive"))}


def remove(db, scene, case_ids=None, detail_selectors=None, reason="", deactivate_scene=False, trash_orphan_assets=False):
    with db:
        db.execute("begin immediate")
        existing = {e["id"]: e for e in catalog(db, archived=True)}
        pictures_before = [a["rel_path"] for c in existing.get(scene, {}).get("components", ())
                           if c["id"] in (case_ids or ()) for a in case_assets(c)]
        out = apply_removal(db, {"scene": scene, "case_ids": case_ids, "details_remove": detail_selectors, "reason": reason,
                                 "deactivate_scene": deactivate_scene}, set(), existing)
        out["trashed_assets"] = trash_unused_assets(db, pictures_before) if trash_orphan_assets else []
        out["version"] = summary(db)["version"]
        return out


def learn(db, raw, allowed, batch, existing, copies):
    c = {k: field(raw, k, 240 if k in ("when", "exclude", "direction") else 800)
         for k in ("before", "choice", "outcome", "preference", "when", "direction", "exclude", "transfer", "exception", "basis")}
    for key, length in (("user_quote", 800), ("target", 300), ("before_state", 1000), ("after_state", 1000),
                        ("spec", 1800), ("anti_patterns", 1000), ("suppress_when", 500)):
        if value := optional_field(raw, key, length):
            c[key] = value
    status = optional_field(raw, "status", 32) or "active"
    if status not in BELIEF_STATUSES:
        raise ValueError("invalid belief status: " + status)
    if status != "active":
        c["status"] = status
    key = field(raw, "scene", 64)
    if not re.fullmatch(r"[a-z][a-z0-9._-]*", key):
        raise ValueError("scene id must be lowercase letters, digits, . _ -")
    refs = raw.get("refs")
    if not isinstance(refs, list) or not set(refs).issubset(allowed) or not set(refs) & batch:
        raise ValueError("refs must include an event from this batch, others must come from leads or additional")
    if c["basis"] not in ("explicit", "edit", "contrast", "inferred"):
        raise ValueError("basis must be explicit, edit, contrast or inferred")
    events = [fetch(db, r) for r in refs]
    if c["basis"] == "inferred" and len({e["sid"] for e in events}) < 2:
        raise ValueError("keep single-thread inference as a lead")
    scope = raw.get("model_scope", [])
    if not isinstance(scope, list) or any(not isinstance(x, str) or not x for x in scope):
        raise ValueError("model_scope must be a list of model names")
    action = raw.get("action", "append")
    if action not in ("append", "revise", "replace"):
        raise ValueError("unknown scene action")
    supersedes, replacements = raw.get("supersedes") or [], raw.get("details_replace") or []
    additions = raw.get("details_append") or []
    if not isinstance(additions, list) or any(not isinstance(x, str) or not x.strip() or len(x) > 1000 for x in additions):
        raise ValueError("details_append must be a list of texts up to 1000 characters")

    prior = existing.get(key)
    if prior and emptied(prior):
        prior = None
    if prior and prior.get("inactive"):
        raise ValueError(f"scene {key} was switched off by the user: use another scene, or restore it first")
    if prior and prior["model_scope"] != scope:
        raise ValueError("preserve scope, use separate scene for model-specific behavior")
    kept = prior if prior and action != "replace" else {}
    rules = details = kept.get("details", [])
    if supersedes or replacements:
        if not prior:
            raise ValueError("cannot supersede or replace in non-existent scene: " + key)
        if action == "replace":
            raise ValueError("action replace rewrites the whole scene: use append with supersedes or details_replace")
        field(raw, "change_reason", 500)
        missing = set(supersedes) - {p["id"] for p in prior["components"]}
        if missing:
            raise ValueError("supersedes unknown case_ids: " + ", ".join(sorted(missing)))
        if supersedes:
            c["supersedes"] = supersedes
        details = apply_detail_replacements(rules, replacements)
        if (carries([p for p in prior["components"] if p["id"] in supersedes], prior)
                or prior["preference"] in rules and prior["preference"] not in details):
            action = "revise"  # The main principle came from what is being replaced.

    # The catalogue shows only the scene line, so it must describe every case in the scene.
    if prior and c["when"] != prior["when"] and not raw.get("scene_when"):
        raise ValueError(f"scene_when is required for scene {key}: one line covering all of its cases. "
                         f"Repeat the current line if it already covers this case: {prior['when']}")
    scene_when = optional_field(raw, "scene_when", 240) or c["when"]
    scene_exclude = optional_field(raw, "scene_exclude", 240) or (prior or c)["exclude"]

    assets = keep_assets(raw.get("assets"), key, copies)
    if assets:
        c["assets"] = assets
    body = compact_case(c)
    part = {"id": "case." + digest([key, refs, body])[:16], "revision": digest([body, assets]), "body": body, "refs": refs,
            "judgment": c, "at": max(e["at"] or "" for e in events)}
    if assets:
        part["assets"] = assets

    if prior and action == "append":
        entry = dict(prior, when=scene_when, exclude=scene_exclude)
    else:
        if prior and (action == "replace" or c["preference"] != prior["preference"]):
            field(raw, "change_reason", 500)
        entry = dict(principle(c), id=key, when=scene_when, exclude=scene_exclude, model_scope=scope)
    entry["components"] = [part, *(p for p in kept.get("components", ()) if p["id"] not in {*supersedes, part["id"]})]
    entry["details"] = details + [d for d in dict.fromkeys(x.strip() for x in additions) if d not in details]
    living = alive(entry["components"])
    if carries(entry["components"], entry) and not carries(living, entry):
        repick(entry)
    if not living and not entry["details"]:
        entry["inactive"] = True
    publish(db, entry, raw.get("change_reason") or c["basis"])
    existing[key] = entry
    db.executemany("insert or ignore into sources values(?,?)", [(part["id"], r) for r in refs])
    db.executemany("update events set state='case' where id=?", [(r,) for r in refs])
    return part["id"]


def apply(db, result):
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    ticket = field(result, "ticket", 80)
    if SECRET.search(encode(result)):
        raise ValueError("credential-like text in study")
    with db:
        db.execute("begin immediate")
        saved = db.execute("select request,result from studies where ticket=?", (ticket,)).fetchone()
        if not saved:
            raise ValueError("this batch expired: run next again")
        if saved["result"]:
            if saved["result"] == encode(result):
                return {"already_applied": True}
            raise ValueError("already applied with different content")
        cases, removals = result.get("cases") or [], result.get("removals") or []
        if not isinstance(cases, list) or not isinstance(removals, list):
            raise ValueError("cases and removals must be lists")
        request, now = json.loads(saved["request"]), versions(db)
        moved = sorted({c.get("scene") for c in [*cases, *removals] if isinstance(c, dict) and depends_on_version(c)
                        and now.get(c.get("scene")) != request.get("scenes", {}).get(c.get("scene"))})
        if moved:
            db.execute("update studies set request=? where ticket=?", (encode(dict(request, scenes=now)), ticket))
            db.commit()
            raise ValueError(f"{', '.join(moved)} changed after this batch was handed out: read it again with atlas, "
                             "adjust the result, then apply it once more")
        batch = request_ids(request, "events")
        votes = result.get("reviews") or {}
        if not isinstance(votes, dict) or not set(votes) <= batch:
            raise ValueError("reviews may only name events of this batch")
        for key in batch:
            memo = votes.get(key, "-")
            if not isinstance(memo, str) or not memo.strip() or len(memo) > 500:
                raise ValueError("a review is a short lead, up to 500 characters")
            db.execute("update events set state=?,memo=? where id=?", ("reviewed" if memo == "-" else "lead", memo, key))
        allowed = batch | request_ids(request, "leads")
        for ref in result.get("additional") or ():
            if fetch(db, ref)["state"] == "private":
                raise ValueError("invalid cross-reference")
            allowed.add(ref)
        grouped = {}  # Rule numbers refer to the scene as shown, so one scene is changed in one step.
        for r in removals:
            g = grouped.setdefault(field(r, "scene", 64), dict(r, case_ids=[], details_remove=[], refs=[]))
            for k in ("case_ids", "details_remove", "refs"):
                g[k] = [*g[k], *(r.get(k) or ())]
            g["deactivate_scene"] = bool(g.get("deactivate_scene") or r.get("deactivate_scene"))
        entries = {e["id"]: e for e in catalog(db, archived=True)}
        removed = [apply_removal(db, r, allowed, entries) for r in grouped.values()]
        copies = {}
        out = {"reviewed": len(batch), "new_cases": [learn(db, c, allowed, batch, entries, copies) for c in cases]}
        for target, data in copies.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if removed:
            out["removals"] = removed
        db.execute("update studies set result=? where ticket=?", (encode(result), ticket))
        return out


def requeue(db):
    with db:
        db.execute("delete from studies where result is null")
    return {"pending": summary(db)["records"].get("pending", 0)}


def restore(db, scene, rev):
    with db:
        db.execute("begin immediate")
        if rev:
            row = db.execute("select body from revisions where scene=? and rev=?", (scene, rev)).fetchone()
            if not row:
                raise ValueError("unknown scene revision")
            entry = json.loads(row[0])
        else:
            current = {e["id"]: e for e in catalog(db)}
            if scene not in current:
                raise ValueError("unknown or inactive scene: " + scene)
            entry = dict(current[scene], inactive=True)
        publish(db, entry, "restore " + str(rev))
        lost = bring_back_assets(entry) if rev else []
    return dict(summary(db), **({"missing_pictures": lost} if lost else {}))


def bring_assets(c, other):
    """Copy a case's pictures from another library. A different picture under the same name gets a new one."""
    for a in case_assets(c):
        origin, rel = other / a["rel_path"].removeprefix("data/"), a["rel_path"]
        if not origin.is_file():
            continue
        data = origin.read_bytes()
        if stored(rel).exists() and stored(rel).read_bytes() != data:
            rel = rel.rpartition("/")[0] + "/" + file_name(origin.name, data)
            for item in [*(c.get("assets") or ()), *((c.get("judgment") or {}).get("assets") or ())]:
                if item["path"].replace("\\", "/").lstrip("/") == a["rel_path"]:
                    item["path"] = rel
        stored(rel).parent.mkdir(parents=True, exist_ok=True)
        stored(rel).write_bytes(data)


def merge(db, folder):
    """Bring another library into this one. The other library is only read."""
    other = Path(folder).expanduser().resolve()
    file = other / "judgments.sqlite"
    if not file.is_file() or other == HOME.resolve():
        raise ValueError("no other library at " + str(other))
    added = {"scenes": 0, "cases": 0}
    with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as old, db:
        old.row_factory = sqlite3.Row
        db.execute("begin immediate")
        for row in old.execute("select * from events where state!='pending'"):
            db.execute("insert into events values(?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(id) do update set state=excluded.state,"
                       "memo=excluded.memo where events.state in ('pending','history') and excluded.state!='history'", tuple(row))
        db.executemany("insert or ignore into sources select ?,? where exists(select 1 from events where id=?)",
                       [(r["item"], r["event"], r["event"]) for r in old.execute("select * from sources")])
        mine = {e["id"]: e for e in catalog(db, archived=True)}
        for theirs in catalog(old):
            entry = mine.get(theirs["id"])
            # Whatever this library ever had is known: what it dropped since then must not come back.
            past = [json.loads(r[0]) for r in db.execute("select body from revisions where scene=?", (theirs["id"],))]
            known = {c["id"] for p in past for c in p["components"]}
            rules = {d for p in past for d in p.get("details", ())}
            cases = [c for c in theirs["components"] if c["id"] not in known]
            details = [d for d in theirs.get("details", ()) if d not in rules]
            if entry and not cases and not details:
                continue
            for c in cases:
                bring_assets(c, other)
            if not entry or emptied(entry):
                merged = dict(theirs, components=cases, details=details)
                if entry and not carries(alive(cases), merged):
                    repick(merged)
                added["scenes"] += 1
            else:
                merged = dict(entry, components=[*entry["components"], *cases], details=[*entry.get("details", ()), *details])
            publish(db, merged, "merge")
            added["cases"] += len(cases)
    return dict(summary(db), added=added)

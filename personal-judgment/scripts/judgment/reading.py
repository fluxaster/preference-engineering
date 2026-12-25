"""How a model reads the library: rules first, newest cases next, one page per tool result."""
from .db import OUTPUT_CHARS, catalog
from .research import alive, case_assets, scene_asset_count

PICTURE_NOTE = "\n附图证据（"  # Older records repeat the picture list inside the text.


def scene_line(e):
    pictures = scene_asset_count(e)
    size = f"{len(e['components'])} 条" + (f"，{pictures} 张图" if pictures else "")
    scope = f"（仅 {'、'.join(e['model_scope'])}）" if e.get("model_scope") else ""
    return f"- {e['id']}（{size}）{scope}：{e['when']}"


def scene_list(db):
    lines = [scene_line(e) + f"\n  不适用：{e['exclude']}" for e in catalog(db)]
    return "\n".join(lines) or "偏好库还是空的。先整理一次最近的会话：运行 next。"


def case_text(c):
    judgment = c.get("judgment") or {}
    head = f"### {c['id']}" + (f"  {c['at'][:10]}" if c.get("at") else "")
    if judgment.get("status") == "provisional":
        head += "（还不确定）"
    lines = [head, c["body"].split(PICTURE_NOTE)[0]]
    if judgment.get("exclude") and "不要用在：" + judgment["exclude"].rstrip("。；;") not in c["body"]:
        lines.append("不要用在：" + judgment["exclude"])  # Older records left it out of the text.
    for a in case_assets(c):
        if a["exists"]:
            lines.append(f"看图：{a['path']}  {a['caption']}")
    return "\n".join(lines)


def read(db, keys, page=1):
    """Text for whole scenes, single cases, or both."""
    wanted = set(keys)
    heads, cases, index = [], [], []
    for e in catalog(db):
        whole = e["id"] in wanted or e.get("direction") in wanted
        chosen = [c for c in e["components"] if whole or c["id"] in wanted or c["id"].removeprefix("case.") in wanted
                  or wanted & {*c.get("refs", ()), *c.get("legacy_refs", ())}]
        if not whole and not chosen:
            continue
        if whole:
            chosen = alive(chosen)
            heads.append(f"# {e['id']}\n适用：{e['when']}\n不适用：{e['exclude']}\n核心原则：{e['preference']}")
            if e.get("details"):
                heads.append("## 细则")
                heads.extend(f"{i}. {d}" for i, d in enumerate(e["details"], 1))
        chosen.sort(key=lambda c: c.get("at", ""), reverse=True)
        cases += [case_text(c) for c in chosen]
        index += [f"- {c['id']}：" + ((c.get("judgment") or {}).get("preference") or c["body"])[:46].replace("\n", " ") for c in chosen]
    if not heads and not cases:
        raise ValueError("no matching scene or case: run atlas without arguments to list them")

    if index and sum(map(len, heads + cases)) > OUTPUT_CHARS:
        heads.extend(["## 全部案例", *index])
    pages, size = [[]], 0
    for text in heads + cases:
        if pages[-1] and size + len(text) > OUTPUT_CHARS:
            pages.append([])
            size = 0
        pages[-1].append(text)
        size += len(text) + 1
    if not 1 <= page <= len(pages):
        raise ValueError(f"page must be 1..{len(pages)}")
    text = "\n".join(pages[page - 1])
    if page < len(pages):
        text += (f"\n\n第 {page} 页，共 {len(pages)} 页。内容没显示全时，加 --page {page + 1} 继续，"
                 "或运行 atlas <案例编号> 单看某一条。")
    return text

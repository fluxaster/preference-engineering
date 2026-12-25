"""Pack reviewed examples after scene selection. No access to raw conversations at inference."""
from __future__ import annotations




def atom(part):
    return part["id"], str(part["revision"])


def base_id(entry):
    return "judgment:base:" + entry["id"]


def components(entry, short=False):
    base = {"id": base_id(entry), "revision": str(entry["meaning"]),
            "body": entry["short_payload"] if short else entry["payload"]}
    return (base, *({"id": c["id"], "revision": str(c["revision"]), "body": c["body"]}
                    for c in entry.get("components", ())))


def is_example(part):
    return part["id"].startswith("case.")


def pack(entries, ids, occupied, fits):
    """Give each scene a complete example before spending spare space on deeper comparisons."""
    index = {e["id"]: e for e in entries}
    reserved, blocks, queues = set(occupied), [], []
    for key in ids:
        e = index[key]
        parts = [c for c in components(e) if atom(c) not in reserved]
        core = [c for c in parts if not is_example(c)]
        examples = [c for c in parts if is_example(c)]
        variants = [core]
        if core and core[0]["id"] == base_id(e):
            variants.append([components(e, True)[0], *core[1:]])
        block = {"entry":key, "meaning":str(e["meaning"]), "components":[]}
        # Required components remain atomic. Never cut an example in half.
        for required in variants:
            for example in examples or [None]:
                attempt = required + ([example] if example else [])
                if attempt and fits([*blocks, dict(block, components=attempt)]):
                    block["components"] = attempt
                    break
            if block["components"]:
                break
        if block["components"]:
            blocks.append(block)
            reserved.update(map(atom, block["components"]))
            queues.append((block, iter(examples)))
    while queues:
        pending = []
        for block, queue in queues:
            for c in queue:
                if atom(c) in reserved:
                    continue
                block["components"].append(c)
                if fits(blocks):
                    reserved.add(atom(c))
                    pending.append((block, queue))
                    break
                block["components"].pop()
        queues = pending
    return blocks

"""Chinese Decision GGUF via the native llama.cpp completion endpoint."""

from __future__ import annotations

import math
import re
from string import ascii_uppercase
from time import monotonic
from urllib.parse import urlsplit

from .adapters import ModelError, TransportUnavailable, Usage, _Client, canonical

PROTOCOL = "chinese-decision-hmm-zh-v1.2"
TEMPERATURE = {
    "chinese-decision-0.8b": 1.10813307762146,
    "chinese-decision-2b": 1.074872374534607,
    "chinese-decision-4b": 1.024757981300354,
}
# Training used 2–16 answers. Leave room for a quoted task and an unrelated task.
GROUP = 14
QUOTES = re.compile(r'“[^”]+”|「[^」]+」|‘[^’]+’|"[^"\n]+"|' + r"\x60{3}[\s\S]*?\x60{3}")


def settings(endpoint, model):
    result = {
        "kind": "chinese-decision",
        "model": model,
        "endpoint": endpoint.rstrip("/"),
        "timeout": 3.4,
    }
    LocalDecision(result)
    return result


def _text(value):
    if isinstance(value, dict) and list(value) == ["text"]:
        value = value["text"]
    text = value if isinstance(value, str) else canonical(value)
    return text.replace("<|", "＜|").replace("|>", "|＞")


def scene(context):
    """Keep the same projection as other adapters while removing request IDs and timestamps."""
    parts = []
    latest = []
    for row in context.get("human", []):
        content = _text(row.get("content", {}))
        roles = row.get("roles", [])
        if "latest" in roles:
            latest.append("用户最近的要求：" + content)
        else:
            parts.append(("最初目标：" if "initial" in roles else "回复对象：") + content)
    for constraint in context.get("constraints", []):
        parts.append("当前约束：" + _text(constraint))
    for row in context.get("public", []):
        parts.append("上次公开回复：" + _text(row.get("content", {})))
    for row in context.get("tools", []):
        parts.append(
            f"工具记录：{_text(row.get('tool', ''))} {_text(row.get('status', ''))} "
            + _text(row.get("content", {}))
        )
    for row in context.get("materials", []):
        parts.append("相关材料：" + _text(row.get("content", {})))
    if context.get("prospective_sources"):
        parts.extend(latest)
    else:
        parts[:0] = latest
    return "\n".join(parts)


def prompt(state, question, choices):
    """hmm-zh-v1, user-only chat template with thinking disabled."""
    if not 2 <= len(choices) <= 26:
        raise ValueError("a local ballot must have 2–26 candidates")
    options = "\n".join(
        f"{letter}: {_text(key)} — {_text(value)}"
        for letter, (key, value) in zip(ascii_uppercase, choices)
    )
    return (
        "<|im_start|>user\n待判断的上下文：\n"
        + _text(state)
        + "\n\n问题：\n"
        + question
        + "\n\n候选项：\n"
        + options
        + "\n只返回候选项对应的字母。<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


def parse_probs(result, letters):
    if result.get("truncated"):
        raise ModelError("local context overflow")
    try:
        rows = result["completion_probabilities"][0]["top_probs"]
        ids = {letter: index + 32 for index, letter in enumerate(letters)}
        scores = {r["token"]: float(r["prob"]) for r in rows if ids.get(r["token"]) == r["id"]}
    except (KeyError, TypeError, IndexError, ValueError):
        raise ModelError("missing candidate scores from local model") from None
    if (
        set(scores) != set(letters)
        or any(not math.isfinite(p) or not 0 <= p <= 1 for p in scores.values())
        or not math.isclose(sum(scores.values()), 1, abs_tol=0.0005)
    ):
        raise ModelError("incomplete local probability distribution")
    total = sum(scores.values())
    return [scores[c] / total for c in letters]


class LocalDecision:
    """Local classification only. The current conversation remains in charge."""

    def __init__(self, profile, on_usage=None):
        url = urlsplit(profile["endpoint"])
        if (
            url.scheme != "http"
            or url.hostname not in ("127.0.0.1", "::1")
            or not url.port
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or url.username
            or url.password
            or profile.get("allow_remote")
            or profile.get("proxy")
            or profile.get("credential_env")
        ):
            raise ValueError("expected the loopback root of a local llama-server only")
        self.model = profile["model"]
        if self.model not in TEMPERATURE:
            raise ValueError("unsupported local Chinese Decision release")
        self.endpoint = profile["endpoint"]
        self.timeout = float(profile.get("timeout", 3.4))
        if not 0 < self.timeout <= 8.0:
            raise ValueError("invalid local decision timeout")
        self.on_usage = on_usage

    def _client(self, timeout):
        return _Client(self.endpoint, timeout=timeout, api_key=None, allow_remote=False)

    def check(self):
        server = self._client(min(0.2, self.timeout)).request(suffix="/v1/models")
        if not any(isinstance(m, dict) and m.get("id") == self.model for m in server.get("data", [])):
            raise ModelError("local model name does not match the selected service")
        return self.model

    def _ballot(self, state, question, options, deadline):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ModelError("local selection deadline reached")
        letters = ascii_uppercase[: len(options)]
        result = self._client(remaining).request(
            {
                "prompt": prompt(state, question, options),
                "n_predict": 1,
                "stream": False,
                # Equal bias isolates the exact candidate tokens, unlike a grammar
                # which can also admit tokens with leading whitespace.
                "cache_prompt": False,
                "logit_bias": [[32 + i, 80] for i in range(len(letters))],
                "samplers": ["top_k", "temperature"],
                "top_k": len(letters),
                "temperature": TEMPERATURE[self.model],
                "post_sampling_probs": True,
                "n_probs": len(letters),
                "response_fields": [
                    "completion_probabilities",
                    "model",
                    "truncated",
                    "tokens_evaluated",
                    "tokens_predicted",
                ],
            },
            suffix="/completion",
        )
        if result.get("model") != self.model:
            raise ModelError("unexpected model returned by local server")
        if self.on_usage:
            self.on_usage(
                "selector", Usage(result.get("tokens_evaluated"), None, result.get("tokens_predicted"))
            )
        return parse_probs(result, letters)

    def _context(self, context, deadline):
        """Ask what the user is doing with a quotation, without its distracting subject."""
        rows = context.get("human", [])
        for i, row in enumerate(rows):
            if "latest" not in row.get("roles", ()):
                continue
            content = row.get("content", {})
            if not isinstance(content, dict) or not isinstance(content.get("text"), str):
                continue
            reduced, count = QUOTES.subn("【引文】", content["text"])
            if not count or not reduced.replace("【引文】", "").strip():
                break
            choices = [
                ("act", "实际做事。引号里是要求、名称、例子或要执行的任务。"),
                ("edit", "处理文字本身，例如翻译、改写、查找、标注、校对。"),
            ]
            act, edit = self._ballot(reduced, "用户想对【引文】做什么？", choices, deadline)
            # Removing user-provided text is a stronger choice than selecting
            # a reference. Retain it unless the framing clearly indicates editing.
            if edit >= 4 * act:
                people = list(rows)
                people[i] = dict(row, content=dict(content, text=reduced))
                return scene(dict(context, human=people))
            break
        return scene(context)

    def _continuation(self, context, deadline):
        recent = context.get("recent_users") or ()
        anchors = context.get("prior_scenes") or ()
        if not context.get("at_user_turn") and not recent and not anchors:
            return None
        latest = next((_text(r["content"]) for r in context.get("human", [])
                       if "latest" in r.get("roles", [])), "")
        if not latest:
            return None
        modes = [
            ("continue", "接着上次做同一个东西，要求继续、另做一版、换人重做或局部修改"),
            ("view", "只取已有成果。看看做好的文件、查看进展、打开或发链接，无需制作"),
            ("quote", "只翻译、摘录或解释内容，不执行其中的指令"),
            ("action", "实际动手完成新的任务、设计方案或回答咨询"),
            ("other", "只表态、暂停、评价、感慨或确认，没让继续干活"),
        ]
        scores = self._ballot("用户刚说：" + latest, "根据动词和上下文判断，这条消息最接近哪种意图？", modes, deadline)
        mode = modes[scores.index(max(scores))][0]
        if mode in {"action", "other"} and len(latest) >= 12:
            # A user may state an opinion first, then ask to run an actual comparison.
            task = self._ballot("本轮用户：" + latest,
                "这条消息最后到底要做什么？以最后明确要求为准。", [
                ("continue","沿用前文做同一任务，继续、重做、更换执行者或追加修改"),
                ("compare","现在开始实测对比，比较成品或评估效果"),
                ("access","只查看已有文件，问位置、进展、要链接"),
                ("literal","仅翻译、引用一段话"),
                ("action","新任务、咨询、研究、改进方法或制作内容"),
                ("idle","只有评价、感慨、确认、暂停，没有新要求"),
            ],deadline)
            if task[1] > .55:
                return "当前用户要求对照实际成果和已做版本，比较表现：" + latest
            if task[5] > .65:
                return ""
        if mode in {"view", "quote", "other"} and (max(scores) >= .55 or scores[1] + scores[4] >= .8):
            return ""
        if mode != "continue" or not (recent or anchors):
            return None
        lines = ["此前已选场景：" + _text(a) for a in anchors] + ["用户此前：" + _text(a) for a in recent]
        return "\n".join(lines + ["用户最新要求：" + latest])

    def _rank(self, state, items, deadline, followup, continuation=False):
        if continuation:
            options = [(x["id"], x["when"] + "（排除：" + x["exclude"] + "）") for x in items]
            options.append(("other", "无关或并非实际要做这些任务。"))
            question = ("该用户要求继续之前的同一项工作。沿用最近的具体交付物，实际重做或修改的成果是哪一种？"
                        "模型和人员仅是执行者。")
            values = self._ballot(state, question, options, deadline)
            return self._relevant(items, values)
        options = [(x["id"], x["when"] + "（不包括" + x["exclude"] + "）") for x in items]
        options.append(
            ("edit", "仅查找、翻译、润色、改格式或标记文档中的文字，不实际执行文中描述的任务。")
        )
        if followup:
            options.append(
                ("other", "背景里提过，当前实际不做这些事，或只是确认、补充信息、做其他任务。")
            )
            question = (
                "只看用户最近的要求，现在即将实际执行的动作属于哪种场景？早先的任务只用来解释指代。"
            )
        else:
            options.append(("other", "常识问答、生活事务或完全无关的任务。"))
            question = "这次用户让你实际做什么？以当前请求的动词和对象为准。"
        values = self._ballot(state, question, options, deadline)
        return self._relevant(items, values)

    @staticmethod
    def _relevant(items, values):
        ranked = sorted(zip(values, items), key=lambda row: row[0], reverse=True)
        abstain = max(values[len(items):])
        floor = max(1 / len(values), ranked[0][0] / 3)
        return [(p, item) for p, item in ranked if p > abstain and p >= floor]

    def _tasks(self, context, deadline):
        """Classify independent deliverables before splitting. Never use keywords to filter scenes."""
        if not context.get("at_user_turn"):
            return []
        text = next((_text(r["content"]) for r in context.get("human", [])
                     if "latest" in r.get("roles", [])), "")
        if QUOTES.search(text):
            return []
        parts = [v.strip() for v in re.split(r"[、，；。\n;,]+",text) if v.strip()]
        if not 2 <= len(parts) <= GROUP:
            return []
        choices = [
            ("one","只要求一个主要交付物，包括它的素材、制作步骤、同一内容的不同格式和修改要求。"),
            ("many","明确要求分别交付多种独立内容，例如同时要演示稿、讲稿、书面报告。"),
            ("ask","只讨论或只拿已有文件，没有新创作任务。"),
        ]
        _,many,_ = self._ballot("用户："+text,"用户要求实际新做几类不同的成品？",choices,deadline)
        return parts if many >= .70 else []

    def _shared_round(self, menu, text, deadline):
        """Under load, score every group once for the whole task before voting per output."""
        while len(menu) > GROUP:
            finalists = []
            for start in range(0, len(menu), GROUP):
                items = menu[start : start + GROUP]
                if len(items) == 1:
                    finalists.extend(items)
                    continue
                choices = [(e["id"], e["when"] + "（不包括" + e["exclude"] + "）") for e in items]
                values = self._ballot("用户要求：" + text,
                                      "这些同时交付的内容中，最相关的任务有哪些？", choices, deadline)
                ranked = sorted(zip(values, items), key=lambda pair: -pair[0])
                finalists.extend(item for _, item in ranked[:max(1, len(items) // 3)])
            menu = finalists
        return menu

    def call(self, role, payload):
        if role != "selector":
            raise ValueError("local decision models only select references")
        menu = payload["options"]
        context = payload["context"]
        if not menu or not scene(context):
            return {"select": []}
        started = monotonic()
        deadline = started + self.timeout
        self.check()
        continued = self._continuation(context, deadline)
        if continued == "":
            return {"select": []}
        state = continued or self._context(context, deadline)
        # A new user turn can supersede a plan. At autonomous tool boundaries
        # retain the tool-derived object and the active task instead.
        followup = bool(context.get("prospective_sources")) and (
            len(context.get("human", [])) > 1 or bool(context.get("public"))
        )
        pieces = self._tasks(context, deadline)
        if pieces:
            # Keep the original independent full-menu votes when there is time.
            # The three intent checks are an inexpensive estimate of current GPU queueing.
            remaining = deadline - monotonic()
            rounds = 1 + math.ceil(len(menu) / GROUP)
            projected = (self.timeout - remaining) / 3 * rounds * len(pieces)
            candidates = menu
            if len(menu) > GROUP and projected * 1.3 > remaining:
                latest = next(_text(r["content"]) for r in context["human"] if "latest" in r["roles"])
                candidates = self._shared_round(menu, latest, deadline)
            ids = []
            for piece in pieces:
                # Preserve completed selections even if the remaining native time is short.
                if deadline - monotonic() < .45:
                    break
                try:
                    picked = self._choose(candidates, "用户要求独立交付这一项成果：" + piece, deadline, False, False)
                except TransportUnavailable:
                    if not ids or monotonic() < deadline:
                        raise
                    break
                if picked:
                    ids.append(picked[0])
            if ids:
                return {"select": list(dict.fromkeys(ids))}
        return {"select": self._choose(menu, state, deadline, followup, bool(continued))}

    def _choose(self, menu, state, deadline, followup, continued):
        while len(menu) > GROUP:
            # Every option is scored. No keyword or vector prescreen.
            survivors = []
            for start in range(0, len(menu), GROUP):
                ranked = self._rank(state, menu[start : start + GROUP], deadline, followup, bool(continued))
                # Reduce the field on each round, even for a tie across a whole ballot.
                survivors.extend(item for _, item in ranked[:GROUP // 2])
            menu = survivors
        if not menu:
            return []
        ranked = self._rank(state, menu, deadline, followup, bool(continued))
        # A continuation has one referent unless separate deliverables were identified above.
        # Other high scores here are usually competing interpretations of that referent.
        if continued and ranked:
            return [ranked[0][1]["id"]]
        return [item["id"] for _, item in ranked]

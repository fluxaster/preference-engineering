"""End-to-end tests in a throwaway home folder. Run: python -m unittest discover tests"""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parent.parent / "personal-judgment"
PNG = base64.b64encode(b"\x89PNG fake").decode()


def ago(days, minute=0):
    return (datetime.now(timezone.utc) - timedelta(days=days) + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def user(text, at, sid="s1", images=0, **extra):
    content = [{"type": "text", "text": text}] if text else []
    content += [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}] * images
    return {"type": "user", "sessionId": sid, "uuid": f"u{at}{text[:5]}", "cwd": "/w", "timestamp": at,
            "message": {"role": "user", "content": content}, **extra}


def reply(text, at, sid="s1", file=None):
    content = [{"type": "text", "text": text}] + ([{"type": "tool_use", "input": {"file_path": file}}] if file else [])
    return {"type": "assistant", "sessionId": sid, "cwd": "/w", "timestamp": at,
            "message": {"role": "assistant", "model": "claude-x", "content": content}}


def queued(text, at, sid="s1", kind="human", mode="prompt"):
    return {"type": "attachment", "sessionId": sid, "uuid": "q" + text, "timestamp": at,
            "attachment": {"type": "queued_command", "prompt": text, "commandMode": mode, "origin": {"kind": kind}}}


class Library(unittest.TestCase):
    folder = "home"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pj-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / self.folder
        self.skill = self.home / ".claude/skills/personal-judgment"
        shutil.copytree(SKILL, self.skill, ignore=shutil.ignore_patterns("data", "data-old", "__pycache__"))
        (self.home / ".claude/projects/p").mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CODEX_", "CLAUDE_CONFIG", "PJ_"))} | {"HOME": str(self.home), "USERPROFILE": str(self.home)}

    def judge(self, *args, ok=True, skill=None, stdin=None, env=None):
        done = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str((skill or self.skill) / "scripts/judge.py"), *args],
                              capture_output=True, input=stdin, text=True, encoding="utf-8", env={**self.env, **(env or {})})
        self.assertEqual(done.returncode == 0, ok, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        try:
            return json.loads(done.stdout)
        except ValueError:
            return done.stdout

    def install(self, *args, **kw):
        return self.judge("install", "--no-schedule", *args, **kw)

    def talk(self, name, *records):
        path = self.home / f".claude/projects/p/{name}.jsonl"
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records), "utf-8")

    def hook(self, **event):
        done = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(self.skill / "scripts/judgment/hook_entry.py")],
                              input=json.dumps(event), capture_output=True, text=True, encoding="utf-8", env=self.env)
        return json.loads(done.stdout)

    def says(self, prompt="写一份海报文案", sid="X", **event):
        out = self.hook(**{"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": prompt, **event})
        return out.get("hookSpecificOutput", {}).get("additionalContext", "")

    def study(self, batch, *cases, ok=True, **extra):
        return self.judge("apply", "-", ok=ok, stdin=json.dumps({"ticket": batch["ticket"], "cases": list(cases), **extra}))

    @staticmethod
    def case(ref, preference="海报标题要小", when="写海报标题", scene="copy", **extra):
        return {"scene": scene, "action": "append", "basis": "explicit", "refs": [ref], "before": "b", "choice": "c", "outcome": "o",
                "preference": preference, "when": when, "exclude": "聊天", "direction": "交付", "transfer": "t", "exception": "无", **extra}

    def one_case(self, **extra):
        self.talk("s1", user("标题太大了", ago(1)), reply("改小了", ago(1, 1)))
        self.install()
        batch = self.judge("next")
        ref = batch["sessions"][0]["events"][0]["id"]
        return ref, self.study(batch, self.case(ref, **extra))["new_cases"][0]


class Installing(Library):
    def test_everything_works_after_one_command(self):
        (self.home / ".codex/sessions").mkdir(parents=True)
        (self.home / ".codex/AGENTS.md").write_text("我的规则\n", "utf-8")
        settings = self.home / ".claude/settings.json"
        mine = {"model": "x", "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
        settings.write_text(json.dumps(mine), "utf-8")
        self.talk("s1", user("太丑了，不要渐变", ago(1)), reply("好", ago(1, 1)))
        out = self.install()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["tools"], ["claude", "codex"])
        self.assertTrue(any("/hooks" in t for t in out["todo"]))
        self.assertEqual(out["start_with"][0]["session"], "s1")
        self.assertEqual(Path(out["library"]), self.home / ".personal-judgment")
        hooks = json.loads(settings.read_text("utf-8"))["hooks"]
        self.assertEqual(hooks["UserPromptSubmit"][0], mine["hooks"]["UserPromptSubmit"][0])
        self.assertEqual(hooks["SessionStart"][0]["matcher"], "compact")
        before = settings.read_bytes(), (self.home / ".codex/hooks.json").read_bytes(), (self.home / ".codex/AGENTS.md").read_bytes()
        self.install()
        self.assertEqual(before, (settings.read_bytes(), (self.home / ".codex/hooks.json").read_bytes(),
                                  (self.home / ".codex/AGENTS.md").read_bytes()), "installing twice changes nothing")
        self.judge("pause")
        self.install()
        self.assertFalse(self.judge("status")["enabled"])
        self.assertNotIn("atlas", (self.home / ".codex/AGENTS.md").read_text("utf-8"))
        self.judge("resume")
        self.assertIn("atlas", (self.home / ".codex/AGENTS.md").read_text("utf-8"))
        shutil.rmtree(self.home / ".codex/sessions")
        self.judge("uninstall")
        self.assertNotIn("hook_entry", (self.home / ".codex/hooks.json").read_text("utf-8"))
        self.assertEqual(json.loads(settings.read_text("utf-8")), mine)
        self.assertEqual((self.home / ".codex/AGENTS.md").read_text("utf-8").strip(), "我的规则")
        self.assertTrue((self.home / ".personal-judgment/judgments.sqlite").exists())
        status = self.judge("status")
        self.assertEqual((status["enabled"], status["tools"]), (False, []))
        self.install()
        self.assertTrue(self.judge("status")["enabled"])

    def test_broken_settings_are_left_alone(self):
        settings = self.home / ".claude/settings.json"
        settings.write_text("{ // comment\n}", "utf-8")
        self.assertIn("nothing was changed", self.install(ok=False)["error"])
        self.assertEqual(settings.read_text("utf-8"), "{ // comment\n}")

    def test_one_broken_file_does_not_keep_the_others_connected(self):
        (self.home / ".codex/sessions").mkdir(parents=True)
        self.install()
        self.judge("--home", str(self.home / "never used"), "uninstall")
        self.assertIn("hook_entry", (self.home / ".codex/hooks.json").read_text("utf-8"))
        for broken in ("{ broken", '{"hooks": null}', '{"hooks": {"Stop": [1]}}'):
            (self.home / ".claude/settings.json").write_text(broken, "utf-8")
            out = self.judge("uninstall")
            self.assertFalse(out["uninstalled"])
            self.assertIn("settings.json", out["problems"][0])
        self.assertNotIn("hook_entry", (self.home / ".codex/hooks.json").read_text("utf-8"))
        self.assertNotIn("atlas", (self.home / ".codex/AGENTS.md").read_text("utf-8"))

    def test_uninstall_keeps_other_plugin_files_and_removes_the_codex_rule_even_with_broken_hooks(self):
        (self.home / ".codex/sessions").mkdir(parents=True)
        (self.home / ".gemini/antigravity/brain").mkdir(parents=True)
        (self.home / ".gemini/antigravity/conversation_summaries.db").touch()
        self.assertTrue(self.install()["ok"])
        plugin = self.home / ".gemini/config/plugins/personal-judgment-hooks"
        (plugin / "notes.md").write_text("mine", "utf-8")
        (self.home / ".codex/hooks.json").write_text("{", "utf-8")
        self.assertFalse(self.judge("uninstall")["uninstalled"])
        self.assertNotIn("atlas", (self.home / ".codex/AGENTS.md").read_text("utf-8"))
        self.assertFalse((plugin / "hooks.json").exists())
        self.assertEqual((plugin / "notes.md").read_text("utf-8"), "mine")

    def test_doctor_repairs_a_lost_hook(self):
        self.install()
        (self.home / ".claude/settings.json").write_text("{}", "utf-8")
        out = self.judge("doctor")
        self.assertTrue(out["ok"])
        self.assertEqual(out["repaired"], ["claude 提醒"])

    def test_a_chosen_folder_is_part_of_every_command(self):
        chosen = self.home / "my library"
        self.talk("s1", user("标题太大了", ago(1)))
        self.judge("--home", str(chosen), "install", "--no-schedule")
        self.assertTrue((chosen / "judgments.sqlite").is_file())
        self.assertFalse((self.home / ".personal-judgment").exists())
        self.assertIn("--home", (self.home / ".claude/settings.json").read_text("utf-8"))
        self.assertIn("--home", self.judge("--home", str(chosen), "daily", "--print"))

    def test_library_moves_out_of_the_skill_and_second_copy_shares_it(self):
        ref, case = self.one_case()
        shutil.move(self.home / ".personal-judgment", self.skill / "data")
        self.assertIn("海报", self.judge("atlas"))
        self.install()
        self.assertFalse((self.skill / "data").exists())
        other = self.home / ".codex/skills/personal-judgment"
        shutil.copytree(self.skill, other)
        self.assertIn(case, self.judge("atlas", "copy", skill=other))

    def test_two_libraries_merge(self):
        self.one_case()
        other = self.home / "other/personal-judgment"
        shutil.copytree(self.skill, other)
        db = {"PJ_HOME": str(other / "data")}
        self.judge("scan", env=db)
        batch = self.judge("next", env=db)
        self.judge("apply", "-", env=db, stdin=json.dumps({"ticket": batch["ticket"], "cases": [
            self.case(batch["sessions"][0]["events"][0]["id"], "图表不用彩虹色", "画图表", "chart")]}))
        todo = self.install(skill=other)["todo"]
        self.assertTrue(any("merge" in t for t in todo), todo)
        out = self.judge("merge", str(other / "data-old"))
        self.assertEqual(out["added"], {"scenes": 1, "cases": 1})
        self.assertIn("画图表", self.judge("atlas"))

    def test_an_upgrade_rebuilds_the_queue_but_keeps_what_was_studied(self):
        ref, case = self.one_case()
        self.talk("s2", user("不要这样", ago(90), "s2"), user("还是不对", ago(1), "s2"))
        file = self.home / ".personal-judgment/judgments.sqlite"
        db = sqlite3.connect(file)
        for key, origin in (("e.ghost", self.home / ".claude/projects/p/s2.jsonl"), ("e.gone", self.home / "deleted.jsonl")):
            db.execute("insert into events values(?,'agent',?,1,'','','','x','','','[]','pending','')", (key, str(origin)))
        db.execute("pragma user_version=2")
        db.commit()
        db.close()
        out = self.judge("scan")
        self.assertEqual((out["waiting"], out["older_history"], out["cases"]), (1, 2, 1))
        self.assertIn(ref, self.judge("source", case))

    def test_release_check_ignores_line_endings(self):
        for file in self.skill.rglob("*"):
            if file.is_file():
                file.write_bytes(file.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        done = subprocess.run([sys.executable, "-I", str(self.skill / "scripts/pack.py"), "--verify"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, "run pack.py --seal before committing")


class InstallingInAwkwardFolder(Library):
    folder = "我的 home (1)"

    def test_spaces_and_chinese(self):
        out = self.install()
        self.assertTrue(out["ok"], out)


class Listening(Library):
    def test_messages_sent_while_working_are_kept_once(self):
        self.talk("s1", user("做一页海报", ago(1)), reply("在做", ago(1, 1)),
                  queued("先停，这个配色太土了，换掉它吧拜托了", ago(1, 2)), queued("这条后来也存成了普通消息", ago(1, 3)),
                  queued("后台任务完成", ago(1, 4), kind="task-notification", mode="task-notification"),
                  queued("别的代理", ago(1, 4), kind="peer"),
                  user("这条后来也存成了普通消息", ago(1, 5)), reply("好", ago(1, 6)))
        self.install()
        said = [e["user"] for e in self.judge("next")["sessions"][0]["events"]]
        self.assertEqual(said, ["做一页海报", "先停，这个配色太土了，换掉它吧拜托了", "这条后来也存成了普通消息"])

    def test_pictures_and_outside_edits_are_reported(self):
        self.talk("s1", user("这里不对", ago(1), images=2), reply("改了", ago(1, 1), file="/w/a.py"),
                  {"type": "attachment", "sessionId": "s1", "timestamp": ago(1, 2),
                   "attachment": {"type": "edited_text_file", "filename": "/w/手改.md"}},
                  user("", ago(1, 3), images=1))
        self.install()
        first, second = self.judge("next")["sessions"][0]["events"]
        self.assertEqual((first["pictures"], first["edited_outside_chat"], first["files"]), ("2", ["/w/手改.md"], ["/w/a.py"]))
        self.assertEqual(second["user"], "[只发了图片]")
        images = self.judge("source", first["id"], "--images")[0]["images"]
        self.assertEqual([Path(p).read_bytes() for p in images], [b"\x89PNG fake"] * 2)

    def test_codex_logs(self):
        folder = self.home / ".codex/sessions/2026"
        folder.mkdir(parents=True)
        at = ago(1)

        def log(name, source, *items):
            meta = {"type": "session_meta", "timestamp": at, "payload": {"id": name, "cwd": "/w", "source": source}}
            (folder / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in (meta, *items)), "utf-8")

        item = {"type": "response_item", "timestamp": at, "payload": {"role": "user", "content": [{"type": "input_text", "text": "改短一点"}]}}
        twin = {"type": "event_msg", "timestamp": at, "payload": {"type": "user_message", "message": "改短一点"}}
        patch = {"type": "response_item", "timestamp": at,
                 "payload": {"type": "custom_tool_call", "input": "*** Begin Patch\n*** Update File: src/a.ts\n@@"}}
        log("main", "cli", item, twin, patch)
        log("child", {"subagent": "review"}, item)
        self.install()
        sessions = self.judge("next")["sessions"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual([(e["user"], e["files"]) for e in sessions[0]["events"]], [("改短一点", ["src/a.ts"])])

    def test_a_sub_agent_report_does_not_hide_the_conversation(self):
        folder = self.home / ".codex/sessions/2026"
        folder.mkdir(parents=True)
        say = lambda text, at: {"timestamp": at, "type": "response_item",
                                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}
        (folder / "a.jsonl").write_text("\n".join(json.dumps(r) for r in (
            {"timestamp": ago(1), "type": "session_meta", "payload": {"id": "main", "source": "cli"}}, say("画图", ago(1)),
            say("<subagent_notification>done</subagent_notification>", ago(1, 1)), say("颜色不对", ago(1, 2)))), "utf-8")
        texts = [e["user"] for e in self.judge("next")["sessions"][0]["events"]]
        self.assertEqual(texts, ["画图", "颜色不对"])

    def test_a_conversation_is_never_handed_out_twice(self):
        self.talk("s1", user("不对", ago(1)))
        self.talk("s10", user("另一个会话", ago(1), "s10"))
        batch = self.judge("next", "--sid", "s1")
        self.assertEqual([s["session"] for s in batch["sessions"]], ["s1"])
        self.assertIn("requeue", self.judge("next", "--sid", "s1")["message"])
        self.judge("requeue")
        self.assertTrue(self.judge("next", "--sid", "s1")["sessions"])

    def test_newest_first_and_old_history_waits(self):
        for name, days in (("old", 90), ("mid", 9), ("new", 1)):
            self.talk(name, user(f"{name} 第一句", ago(days), name), user(f"{name} 第二句", ago(days, 1), name))
        out = self.install()
        self.assertEqual((out["waiting"], out["older_history"]), (4, 2))
        first = self.judge("next", "--limit", "2")
        self.assertEqual([e["user"] for e in first["sessions"][0]["events"]], ["new 第一句", "new 第二句"])
        self.assertEqual(self.judge("next", "--sid", "old")["sessions"][0]["events"][0]["user"], "old 第一句")
        self.assertEqual(self.judge("next")["sessions"][0]["session"], "mid")
        self.assertEqual(self.judge("next")["sessions"], [])
        self.study(first)
        self.judge("requeue")
        self.assertEqual(self.judge("next")["remaining"], 0)

    def test_an_abandoned_batch_comes_back(self):
        self.talk("s1", user("不要这样", ago(1)))
        self.install()
        batch = self.judge("next")
        with sqlite3.connect(self.home / ".personal-judgment/judgments.sqlite") as db:
            db.execute("update studies set at=at-8000")
        db.close()
        self.assertEqual(len(self.judge("next")["sessions"]), 1)
        self.assertIn("run next again", self.study(batch, ok=False)["error"])

    def test_short_conversations_count_their_paths_toward_the_batch_size(self):
        for i in range(24):
            sid = f"session-{i}-" + "a" * 60
            self.talk(sid, user("改短一点", ago(1, i), sid))
        batch = self.judge("next", env={"CODEX_THREAD_ID": "test"})
        self.assertLess(len(json.dumps(batch, ensure_ascii=False, indent=1)), 9000)
        self.assertEqual(len(batch["sessions"]) + batch["remaining"], 24)

    def test_a_batch_fits_in_one_tool_result(self):
        self.talk("s1", *[user(f"第{i}条" + "很长" * 3000, ago(1, i)) for i in range(20)])
        self.install()
        self.assertLess(len(json.dumps(self.judge("next"), ensure_ascii=False, indent=1)), 29000)


class Reminding(Library):
    def test_catalogue_then_nudge_then_catalogue_again_after_compaction(self):
        self.one_case()
        first = self.says()
        self.assertIn("copy（1 条）：写海报标题。不适用：聊天", first)
        self.assertLess(len(self.says("继续")), 500)
        again = self.hook(hook_event_name="SessionStart", source="compact", session_id="X")["hookSpecificOutput"]
        self.assertEqual((again["hookEventName"], "写海报标题" in again["additionalContext"]), ("SessionStart", True))
        self.assertIn("personal_judgment_check", self.says("再来"))
        self.assertEqual(self.hook(hook_event_name="SessionStart", source="startup", session_id="X"), {})

    def test_silent_when_empty_paused_or_studying(self):
        self.install()
        self.assertEqual(self.says(), "")
        self.one_case()
        self.judge("pause")
        self.assertEqual(self.says(), "")
        self.judge("resume")
        self.env["PJ_STUDY"] = "1"
        self.assertEqual(self.says(), "")

    def test_a_broken_library_is_mentioned_once(self):
        self.one_case()
        (self.home / ".personal-judgment/judgments.sqlite").write_bytes(b"not a database, not at all" * 40)
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "X", "prompt": "写"}
        self.assertIn("doctor", self.hook(**event)["systemMessage"])
        self.assertEqual(self.hook(**event), {})


class Learning(Library):
    def test_the_scene_line_must_cover_new_cases(self):
        ref, _ = self.one_case()
        self.talk("s2", user("周报别写空话", ago(0, -5), "s2"))
        self.judge("scan")
        batch = self.judge("next")
        new = self.case(batch["sessions"][0]["events"][0]["id"], "周报不写空话", "写周报")
        self.assertIn("写海报标题", self.study(batch, new, ok=False)["error"])
        self.study(batch, {**new, "scene_when": "写海报标题和周报"})
        self.assertIn("写海报标题和周报", self.says())

    def test_pictures_are_copied_in_and_survive_a_rollback(self):
        photo = self.home / "桌面 图[1].png"
        photo.write_bytes(b"picture")
        _, case = self.one_case(assets=[{"path": str(photo), "kind": "after", "caption": "改后"}])
        photo.unlink()
        kept = next((self.home / ".personal-judgment/assets/copy").glob("桌面 图*.png"))
        self.assertIn(kept.as_posix(), self.judge("atlas", "copy"))
        rev = self.judge("revisions", "copy")[0]["rev"]
        self.judge("remove", "copy", "--case", case, "--reason", "x", "--trash-orphan-assets")
        self.assertFalse(kept.exists())
        self.assertNotIn("missing_pictures", self.judge("restore", "copy", str(rev)))
        self.assertEqual(kept.read_bytes(), b"picture")

    def test_long_scenes_are_paged_with_rules_first(self):
        self.talk("s1", *[user(f"第{i}条不对", ago(1, i)) for i in range(20)])
        self.install()
        batch = self.judge("next")
        refs = [e["id"] for e in batch["sessions"][0]["events"]]
        self.study(batch, *[self.case(r, f"原则{i}", scene_when="写海报标题", spec="做法" * 850,
                                      details_append=[f"细则{i}"]) for i, r in enumerate(refs)])
        page = self.judge("atlas", "copy")
        self.assertLess(len(page), 25000)
        self.assertLess(page.index("细则19"), page.index("### case."))
        self.assertIn("--page 2", page)
        self.assertEqual(page.count("- case."), 20)
        seen, n = page.count("### case."), 2
        while "--page" in page:
            page = self.judge("atlas", "copy", "--page", str(n))
            seen, n = seen + page.count("### case."), n + 1
        self.assertEqual(seen, 20)

    def test_long_rules_are_paged_and_backfilled_cases_stay_after_newer_ones(self):
        _, recent = self.one_case()
        self.talk("old", user("旧要求", ago(60), "old"), user("上周要求", ago(7), "old"))
        batch = self.judge("next", "--history")
        ref, last_week = (e["id"] for e in batch["sessions"][0]["events"])
        rules = [f"{i}" + "甲" * 900 for i in range(35)]
        _, old = self.study(batch, self.case(last_week, "上周要求"), self.case(ref, "旧要求", details_append=rules))["new_cases"]
        pages = [self.judge("atlas", "copy")]
        while "--page" in pages[-1]:
            pages.append(self.judge("atlas", "copy", "--page", str(len(pages) + 1)))
        self.assertLess(max(map(len, pages)), 25000)
        text = "\n".join(pages)
        self.assertLess(text.index("35. 34甲"), text.index("### " + recent))
        self.assertLess(text.index("### " + recent), text.index("### " + old))
        self.judge("remove", "copy", "--case", recent, "--reason", "撤回")
        self.assertIn("核心原则：上周要求", self.judge("atlas", "copy"))

    def test_replacing_an_old_case(self):
        ref, old = self.one_case(details_append=["【字号】小"])
        self.talk("s2", user("现在要大", ago(0, -5), "s2"))
        self.judge("scan")
        batch = self.judge("next")
        new = self.case(batch["sessions"][0]["events"][0]["id"], "海报标题要大", supersedes=[old], change_reason="变了",
                        details_replace=[{"match": "【字号】", "new": "【字号】大"}])
        self.study(batch, new)
        text = self.judge("atlas", "copy")
        self.assertNotIn(old, text)
        self.assertIn("【字号】大", text)
        self.assertNotIn("【字号】小", text)
        self.assertIn("核心原则：海报标题要大", text)

    def test_rules_are_removed_by_the_number_shown(self):
        _, case = self.one_case(details_append=["aaa", "bbb", "ccc"])
        self.assertIn("2. bbb", self.judge("atlas", "copy"))
        out = self.judge("remove", "copy", "--detail", "1", "--detail", "3", "--reason", "x")
        self.assertEqual(out["removed_details"], ["aaa", "ccc"])
        self.judge("remove", "copy", "--case", case, "--reason", "x")
        self.assertNotIn("海报标题要小", self.judge("atlas", "copy"))
        self.assertIn("核心原则：bbb", self.judge("atlas", "copy"))
        self.judge("remove", "copy", "--detail", "1", "--reason", "x")
        self.assertIn("空的", self.judge("atlas"))
        self.talk("s2", user("标题要大", ago(0, -5), "s2"))
        batch = self.judge("next")
        self.study(batch, self.case(batch["sessions"][0]["events"][0]["id"], "海报标题要大", details_append=["ddd"]))
        self.assertIn("核心原则：海报标题要大", self.judge("atlas", "copy"))

    def test_a_scene_that_changed_meanwhile_is_read_again_first(self):
        self.one_case(details_append=["aaa", "bbb", "ccc"])
        self.talk("s2", user("不对", ago(0, -5), "s2"))
        batch = self.judge("next")
        self.judge("remove", "copy", "--detail", "1", "--reason", "x")
        change = {"removals": [{"scene": "copy", "details_remove": [2], "reason": "x"}]}
        self.assertIn("read it again", self.study(batch, ok=False, **change)["error"])
        self.assertIn("2. ccc", self.judge("atlas", "copy"))
        change["removals"][0]["details_remove"] = [1]
        self.study(batch, **change)
        self.assertIn("1. ccc", self.judge("atlas", "copy"))

    def test_one_scene_may_be_listed_twice_in_removals(self):
        self.one_case(details_append=["aaa", "bbb", "ccc"])
        self.talk("s2", user("不对", ago(0, -5), "s2"))
        self.study(self.judge("next"), removals=[{"scene": "copy", "details_remove": [n], "reason": "x"} for n in (1, 2)])
        self.assertIn("1. ccc", self.judge("atlas", "copy"))

    def test_a_retracted_case_never_leads_a_scene(self):
        self.talk("s1", user("标题要小", ago(1)), user("标题要大", ago(1, 1)))
        self.install()
        batch = self.judge("next")
        first, second = (e["id"] for e in batch["sessions"][0]["events"])
        self.study(batch, self.case(first, "标题要小", status="retracted"))
        self.assertIn("空的", self.judge("atlas"))
        batch = self.judge("next", "--event", second)
        self.study(batch, self.case(second, "标题要大"))
        self.assertIn("核心原则：标题要大", self.judge("atlas", "copy"))

    def test_merging_an_old_copy_does_not_bring_back_what_was_replaced(self):
        _, old = self.one_case(details_append=["【字号】小"])
        shutil.copytree(self.home / ".personal-judgment", self.home / "copy")
        self.talk("s2", user("现在要大", ago(0, -5), "s2"))
        batch = self.judge("next")
        self.study(batch, self.case(batch["sessions"][0]["events"][0]["id"], "海报标题要大", supersedes=[old], change_reason="变了",
                                    details_replace=[{"match": "【字号】", "new": "【字号】大"}]))
        self.judge("merge", str(self.home / "copy"))
        text = self.judge("atlas", "copy")
        self.assertNotIn(old, text)
        self.assertNotIn("【字号】小", text)

    def test_merging_keeps_what_the_other_library_already_studied(self):
        _, case = self.one_case()
        other = self.home / "other"
        shutil.move(self.home / ".personal-judgment", other)
        self.assertEqual(self.judge("scan")["waiting"], 1)
        self.judge("merge", str(other))
        self.assertEqual(self.judge("status")["waiting"], 0)
        self.assertIn(case, self.judge("atlas", "copy"))

    def test_same_picture_name_in_two_libraries(self):
        photo = self.home / "a.png"
        photo.write_bytes(b"one")
        self.one_case(assets=[{"path": str(photo), "kind": "after", "caption": "x"}])
        mine = next((self.home / ".personal-judgment/assets/copy").iterdir())
        other = self.home / "other"
        shutil.copytree(self.home / ".personal-judgment", other)
        (other / "assets/copy" / mine.name).write_bytes(b"two")
        db = sqlite3.connect(other / "judgments.sqlite")
        db.execute("update revisions set scene='chart',body=replace(replace(body,'\"id\":\"copy\"','\"id\":\"chart\"'),'case.','case.x')")
        db.commit()
        db.close()
        self.judge("merge", str(other))
        shown = [x.split()[0][3:] for x in self.judge("atlas", "copy", "chart").splitlines() if x.startswith("看图：")]
        self.assertEqual(sorted(Path(x).read_bytes() for x in shown), [b"one", b"two"])

    def test_reading_works_when_the_library_cannot_be_written(self):
        self.one_case()
        file = self.home / ".personal-judgment/judgments.sqlite"
        file.chmod(0o444)
        self.addCleanup(file.chmod, 0o644)
        self.assertIn("海报标题要小", self.judge("atlas", "copy"))


class Daily(Library):
    def fake(self, name):
        """A stand-in command line tool that records how it was called and studies nothing."""
        folder = self.tmp / "bin"
        folder.mkdir(exist_ok=True)
        script = folder / f"{name}.py"
        script.write_text("import sys,os,json\njson.dump({'args':sys.argv[1:],'stdin':sys.stdin.buffer.read().decode(),'cwd':os.getcwd(),"
                          f"'study':os.environ.get('PJ_STUDY')}},open(r'{self.tmp / 'call.json'}','w'))\nprint('整理完成')", "utf-8")
        if os.name == "nt":
            (folder / f"{name}.cmd").write_text(f'@"{sys.executable}" -X utf8 "%~dp0{name}.py" %*\n', "utf-8")
        else:
            (folder / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" -X utf8 "{script}" "$@"\n', "utf-8")
            (folder / name).chmod(0o755)
        return str(next(p for p in (folder / f"{name}.cmd", folder / name) if p.exists()))

    def ready(self, runner):
        self.install()
        path = self.home / ".personal-judgment/settings.json"
        settings = json.loads(path.read_text("utf-8"))
        settings["study"] = {"runner": runner, "exe": self.fake(runner), "at": "09:20", "model": None, "path": os.environ["PATH"]}
        path.write_text(json.dumps(settings), "utf-8")

    def test_uninstall_reports_an_unreadable_crontab(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "path", [str(self.skill / "scripts"), *sys.path]):
            from judgment import schedule
            with patch.object(schedule, "WINDOWS", False), patch.object(sys, "platform", "linux"), \
                    patch.object(shutil, "which", return_value="crontab"), patch.object(schedule, "_crontab", side_effect=OSError):
                with self.assertRaises(OSError):
                    schedule.uninstall()

    def test_no_new_conversation_costs_nothing(self):
        self.ready("claude")
        self.assertIn("没有启动 AI", self.judge("daily")["message"])
        self.assertFalse((self.tmp / "call.json").exists())

    def test_a_tool_that_is_not_signed_in_is_replaced_or_reported_once(self):
        self.talk("s1", user("不要这样", ago(1)))
        self.ready("claude")
        script = self.tmp / "bin/claude.py"
        script.write_text("print('{\"loggedIn\": false}')\nraise SystemExit(1)", "utf-8")
        path = self.home / ".personal-judgment/settings.json"
        settings = json.loads(path.read_text("utf-8"))
        settings["study"]["path"] = str(self.tmp / "bin")
        path.write_text(json.dumps(settings), "utf-8")
        self.assertIn("还没有登录", self.judge("daily")["message"])
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "X", "prompt": "写"}
        self.assertIn("还没有登录", self.hook(**event)["systemMessage"])
        self.assertNotIn("systemMessage", self.hook(**event))
        self.fake("codex")
        out = self.judge("daily")
        self.assertEqual((out["ok"], out["runner"]), (True, "codex"))

    def test_a_busy_library_is_not_reported_as_nothing_new(self):
        self.ready("claude")
        self.talk("s1", user("不要这样", ago(1)))
        db = sqlite3.connect(self.home / ".personal-judgment/judgments.sqlite")
        db.execute("begin immediate")
        self.assertFalse(self.judge("daily")["ok"])
        db.close()

    def test_runner_gets_the_prompt_and_its_own_session_is_never_studied(self):
        for runner, flag in (("claude", "--allowedTools"), ("codex", "danger-full-access")):
            self.talk(runner, user("不要这样 " + runner, ago(1), runner))
            self.ready(runner)
            out = self.judge("daily")
            self.assertEqual((out["ok"], out["message"]), (True, "整理完成"))
            call = json.loads((self.tmp / "call.json").read_text())
            self.assertIn(flag, " ".join(call["args"]))
            self.assertEqual((call["study"], Path(call["cwd"])), ("1", self.home / ".personal-judgment"))
            self.assertNotIn("<JUDGE>", call["stdin"])
            self.talk("study", user(call["stdin"], ago(0, -1), "study"))
            waiting = self.judge("status")["waiting"]
            self.assertEqual(self.judge("scan")["waiting"], waiting)


if __name__ == "__main__":
    unittest.main()

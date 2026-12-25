from __future__ import annotations

import json
import os
import time
import unittest
from datetime import UTC, datetime
from typing import Any

from claude_kit_audit import kit, skills
from claude_kit_audit.paths import parse_ts
from helpers import TS, HomeCase, hook_line, skill, tool_line, write

T = parse_ts(TS) or 0.0
DAY = TS[:10]
HOOK = "python3 ~/.claude/hooks/guard.py"


def now_ts(back: float = 3600) -> str:
    return datetime.fromtimestamp(time.time() - back, UTC).isoformat()  # inside any window


def flat(days: dict[str, Any] | None) -> dict[str, Any]:
    total = kit.empty_agg()
    for agg in (days or {}).values():
        kit.merge(total, agg)
    return total


class ScanLines(HomeCase):
    def test_counts_tools_docs_skills_and_hooks_and_keeps_no_words(self) -> None:
        home = str(self.home)
        lines = [
            tool_line("Read", {"file_path": f"{home}/.claude/docs/release-guide.md"}),
            tool_line(
                "Read", {"file_path": f"{home}/work/private-notes.txt"}
            ),  # not a doc: not kept
            tool_line("Skill", {"skill": "planner", "args": "x"}),
            tool_line(
                "Bash",
                {
                    "command": "sed -n 1,40p ~/.claude/docs/oncall.md && cat ~/.claude/docs/oncall.md"
                },
            ),
            tool_line("mcp__tracker__list_items", {"query": "x"}),
            tool_line("mcp__tracker__list_items", {"query": "y"}),
            hook_line("hook_success", HOOK, 12),
            hook_line("hook_success", HOOK, "30"),  # the time can be a text
            hook_line("hook_non_blocking_error", HOOK, 5, stderr="Failed: token-abc", exitCode=2),
            hook_line("hook_blocking_error", HOOK, 7),
            hook_line("hook_cancelled", HOOK, 5003, timedOut=True),
            hook_line("hook_cancelled", HOOK, 40, timedOut=False),
            hook_line("hook_cancelled", "", 0),  # a person pressed the stop key: no command
            hook_line("hook_additional_context", "", 0),  # no command: not a run
            b'{"type":"user","message":"a plain line"}',
            b'not json at all "tool_use"',
        ]
        days = kit.scan_lines(lines)
        self.assertEqual(list(days), [DAY])  # counted by the day of each record
        agg = days[DAY]
        self.assertEqual(agg["tools"]["mcp__tracker__list_items"], [2, T])
        self.assertEqual(
            agg["reads"],
            {
                f"{home}/.claude/docs/release-guide.md": [1, T],
                f"{home}/.claude/docs/oncall.md": [1, T],  # one command, one read
            },
        )
        self.assertEqual(agg["skills"], {"planner": [1, T]})
        h = agg["hooks"][HOOK]
        self.assertEqual((h["ok"], h["err"], h["cut"], h["block"]), (2, 1, 1, 1))
        self.assertEqual(h["ms"], {"PreToolUse": [12, 30, 5, 7]})  # not the cut one
        self.assertEqual(h["error"], "exit 2")  # the exit code, never the hook's output
        self.assertEqual(set(agg), {"tools", "reads", "skills", "hooks"})
        kept = json.dumps(agg)
        for word in ("words", "token-abc", "private-notes"):
            self.assertNotIn(word, kept)

    def test_a_request_blob_is_not_counted_again(self) -> None:
        blob = b'{"type":"api-request-blob","x":' + tool_line("Bash", {"command": "ls"}) + b"}"
        days = kit.scan_lines([blob, tool_line("Bash", {"command": "ls"})])
        self.assertEqual(flat(days)["tools"]["Bash"][0], 1)


class ScanFiles(HomeCase):
    def test_a_cut_last_line_waits_for_the_next_scan(self) -> None:
        f = self.tmp / "s.jsonl"
        whole = tool_line("Bash", {"command": "ls"})
        f.write_bytes(whole + b"\n" + whole[:30])
        _, offset, days, head = kit.scan_file(str(f), 0)
        self.assertEqual(offset, len(whole) + 1)
        self.assertEqual(flat(days)["tools"]["Bash"][0], 1)
        self.assertTrue(head)
        with f.open("ab") as out:
            out.write(whole[30:] + b"\n")
        _, offset2, days2, _ = kit.scan_file(str(f), offset)
        self.assertEqual(offset2, f.stat().st_size)
        self.assertEqual(flat(days2)["tools"]["Bash"][0], 1)

    def test_reads_only_what_was_added_and_again_a_file_that_shrank(self) -> None:
        root = self.tmp / "projects"
        (root / "p" / "sub" / "subagents").mkdir(parents=True)
        a = root / "p" / "a.jsonl"
        b = root / "p" / "sub" / "subagents" / "b.jsonl"  # a subagent's transcript counts too
        line = tool_line("Bash", {"command": "ls"}, ts=now_ts()) + b"\n"
        a.write_bytes(line)
        b.write_bytes(line * 2)
        old = root / "p" / "old.jsonl"
        old.write_bytes(line)
        when = time.time() - 40 * 86400
        os.utime(old, (when, when))  # outside the window
        cache = self.tmp / "scan.json"
        now = time.time()
        total = kit.scan(now, root, cache)
        self.assertEqual((total["tools"]["Bash"][0], total["files"]), (3, 2))
        with a.open("ab") as out:
            out.write(line)
        self.assertEqual(kit.scan(now, root, cache)["tools"]["Bash"][0], 4)  # not 7
        a.write_bytes(line)  # rewritten shorter: read again from the start
        self.assertEqual(kit.scan(now, root, cache)["tools"]["Bash"][0], 3)

    def test_a_bad_cache_is_read_again(self) -> None:
        root = self.tmp / "projects"
        f = write(root / "p" / "a.jsonl", "")
        f.write_bytes(tool_line("Bash", {"command": "ls"}, ts=now_ts()) + b"\n")
        cache = self.tmp / "scan.json"
        cache.write_text(json.dumps({"files": {str(f): {"v": 0, "offset": "x"}}}))
        self.assertEqual(kit.scan(time.time(), root, cache)["tools"]["Bash"][0], 1)
        cache.write_text("not json")
        self.assertEqual(kit.scan(time.time(), root, cache)["tools"]["Bash"][0], 1)

    def test_the_pool_counts_the_same_as_one_process(self) -> None:
        root = self.tmp / "projects"
        line = tool_line("Bash", {"command": "ls"}, ts=now_ts()) + b"\n"
        for i in range(kit.POOL_FROM):
            write(root / "p" / f"{i}.jsonl", "").write_bytes(line)
        total = kit.scan(time.time(), root, self.tmp / "scan.json", workers=2)
        self.assertEqual(
            (total["tools"]["Bash"][0], total["files"]), (kit.POOL_FROM, kit.POOL_FROM)
        )

    def test_the_window_is_by_the_day_of_each_record(self) -> None:
        now = time.time()
        inside, outside = kit.day_of(now - 86400), kit.day_of(now - 40 * 86400)
        one = {"tools": {"Bash": [1, now]}, "reads": {}, "skills": {}, "hooks": {}}
        entries = {"f": {"days": {inside: one, outside: one, kit.NO_DAY: one}}}
        self.assertEqual(kit.window_total(entries, now)["tools"]["Bash"][0], 1)

    def test_the_window_keeps_the_recent_hooks_apart(self) -> None:
        now = time.time()
        late, early = kit.day_of(now - 86400), kit.day_of(now - 20 * 86400)

        def day(err: int) -> dict[str, Any]:
            return {**kit.empty_agg(), "hooks": {HOOK: {**kit.empty_hook(), "err": err}}}

        total = kit.window_total({"f": {"days": {late: day(1), early: day(5)}}}, now)
        self.assertEqual(total["hooks"][HOOK]["err"], 6)
        self.assertEqual(total["recent"][HOOK]["err"], 1)

    def test_a_hook_error_is_its_newest_whatever_the_merge_order(self) -> None:
        old = {**kit.empty_hook(), "err": 1, "error": "exit 1", "error_at": 10.0, "last": 10.0}
        new = {**kit.empty_hook(), "err": 1, "error": "exit 2", "error_at": 20.0, "last": 20.0}
        for first, second in ((old, new), (new, old)):
            into = kit.empty_agg()
            kit.merge(into, {**kit.empty_agg(), "hooks": {HOOK: first}})
            kit.merge(into, {**kit.empty_agg(), "hooks": {HOOK: second}})
            self.assertEqual(into["hooks"][HOOK]["error"], "exit 2")


class Hooks(HomeCase):
    def test_failing_slow_or_missing_by_its_own_numbers(self) -> None:
        there = write(self.tmp / "ok.py", "")
        settings = {
            "hooks": {
                "PreToolUse": [
                    {
                        "hooks": [
                            {"command": f"python3 {there}"},
                            {"command": f"python3 {self.tmp}/gone.py"},
                        ]
                    }
                ],
                "Stop": [{"hooks": [{"command": "~/.claude/hooks/absent.sh --flag"}]}],
            }
        }
        seen = {
            f"python3 {there}": {**kit.empty_hook(), "ok": 90, "err": 10, "last": 5.0,
                                 "error": "exit 1", "ms": {"PreToolUse": [10] * 80 + [900] * 20}},
            "node ${CLAUDE_PLUGIN_ROOT}/hooks/x.mjs": {**kit.empty_hook(), "ok": 4, "event": "Stop"},
        }  # fmt: skip
        got = {i.name: i for i in kit.hook_items(settings, seen)}
        self.assertEqual(got["ok.py"].flags, ["failing", "slow"])
        self.assertEqual(
            (got["ok.py"].runs, got["ok.py"].errors, got["ok.py"].p90_ms), (100, 10, 900)
        )
        self.assertEqual(got["ok.py"].note, "newest error: exit 1")
        self.assertEqual(got["gone.py"].flags, ["missing"])
        self.assertEqual(got["absent.sh"].flags, ["missing"])
        self.assertEqual(got["x.mjs"].flags, [])  # a plugin's hook, seen only in the transcripts
        self.assertIn("plugin or project", got["x.mjs"].where)

    def test_missing_file_judges_only_paths_it_can_read(self) -> None:
        self.assertEqual(kit.missing_file("node ${CLAUDE_PLUGIN_ROOT}/hooks/x.mjs"), "")
        self.assertEqual(kit.missing_file('"$CLAUDE_PROJECT_DIR"/.claude/hooks/x.sh'), "")
        self.assertEqual(kit.missing_file("$CLAUDE_PROJECT_DIR/.claude/hooks/x.sh"), "")
        self.assertEqual(kit.missing_file("echo done"), "")
        self.assertEqual(kit.missing_file('python3 "/nowhere/x.py"'), "/nowhere/x.py")
        self.assertEqual(kit.missing_file("~/.claude/hooks/none.sh"), "~/.claude/hooks/none.sh")
        write(self.roots.claude / "hooks" / "here.sh", "")
        self.assertEqual(kit.missing_file("bash $HOME/.claude/hooks/here.sh"), "")

    def test_judged_by_event_and_on_recent_runs(self) -> None:
        window = {**kit.empty_hook(), "ok": 50, "err": 30, "error": "exit 1",
                  "ms": {"UserPromptSubmit": [800] * 10}}  # fmt: skip
        calm = {**kit.empty_hook(), "ok": 50, "ms": {"UserPromptSubmit": [800] * 10}}
        it = kit.hook_item("x.sh", "UserPromptSubmit", window, "", "settings", calm)
        self.assertEqual(it.flags, [])  # the errors stopped; 800 ms is under this event's 1000
        self.assertEqual(it.errors, 30)  # the window's count still shows
        fast = {**kit.empty_hook(), "ok": 50, "ms": {"PreToolUse": [800] * 10}}
        self.assertEqual(kit.hook_item("x.sh", "PreToolUse", fast, "", "settings").flags, ["slow"])
        cut = {**kit.empty_hook(), "ok": 2, "cut": 25}
        it = kit.hook_item("x.sh", "Stop", cut, "", "settings")
        self.assertEqual(it.flags, ["failing"])
        self.assertEqual(it.note, "25 runs cut at the time limit in 7 days")
        few = {**kit.empty_hook(), "ok": 2, "cut": 5}  # too few good runs on record to judge
        self.assertEqual(kit.hook_item("x.sh", "Stop", few, "", "settings").flags, [])


class Items(HomeCase):
    def test_plugins_flag_a_missing_folder_and_unused_only_without_hooks(self) -> None:
        used, idle, hooked = self.tmp / "used", self.tmp / "idle", self.tmp / "hooked"
        for p in (used, idle, hooked / "hooks"):
            p.mkdir(parents=True)
        installed = {
            "plugins": {
                "used@m": [{"installPath": str(used)}],
                "idle@m": [{"installPath": str(idle)}],
                "hooked@m": [{"installPath": str(hooked)}],
                "gone@m": [{"installPath": str(self.tmp / "gone")}],
                "off@m": [{"installPath": str(idle)}],
                "types-lsp@m": [{"installPath": str(idle)}],
            }
        }
        on = {k: k != "off@m" for k in installed["plugins"]}
        tools = {"mcp__plugin_used_srv__go": [2, 9.0]}
        calls = {"used:helper": [1, 12.0]}
        got = {i.name: i for i in kit.plugin_items(installed, {"enabledPlugins": on}, tools, calls)}
        self.assertEqual(
            (got["used@m"].uses, got["used@m"].last, got["used@m"].flags), (3, 12.0, [])
        )
        self.assertEqual(got["idle@m"].flags, ["unused"])
        self.assertEqual(got["hooked@m"].flags, [])  # its hooks may run unseen
        self.assertEqual(got["gone@m"].flags, ["missing"])
        self.assertEqual((got["off@m"].flags, got["off@m"].note), ([], "installed, not enabled"))
        self.assertEqual(got["types-lsp@m"].flags, [])

    def test_mcp_servers_count_their_tool_calls(self) -> None:
        cfg = {"mcpServers": {"tracker": {}, "idle-server": {}}}
        tools = {
            "mcp__tracker__a": [2, 5.0],
            "mcp__tracker__b": [1, 7.0],
            "mcp__trackerx__c": [9, 9.0],
        }
        got = {i.name: i for i in kit.mcp_items(cfg, tools)}
        self.assertEqual(
            (got["tracker"].uses, got["tracker"].last, got["tracker"].flags), (3, 7.0, [])
        )
        self.assertEqual(got["idle-server"].flags, ["unused"])
        self.assertEqual(kit.mcp_items({}, tools), [])

    def test_rules_have_a_size_and_docs_a_read_count(self) -> None:
        r = self.roots
        write(r.rules / "style.md", "12345")
        read = write(r.docs / "guide.md", "x")
        write(r.docs / "deep" / "never.md", "x")
        rules = kit.rule_items(r.rules)
        self.assertEqual([(i.name, i.size, i.flags) for i in rules], [("style", 5, [])])
        docs = {i.name: i for i in kit.doc_items({str(read): [4, 8.0]}, r.docs)}
        self.assertEqual((docs["guide.md"].uses, docs["guide.md"].flags), (4, []))
        self.assertEqual(docs["deep/never.md"].flags, ["unused"])

    def test_skill_rows_come_from_the_skills_view(self) -> None:
        r = self.roots
        skill(r.claude, "used", "Resize images.")
        skill(r.claude, "idle", "Convert tables.")
        skill(r.claude, "typed", "Only typed.", "disable-model-invocation: true\n")
        (r.skills / "stray").mkdir()
        entries = skills.inventory(r)
        uses = {"used": skills.Use(count=2, last="2026-03-10T10:00:00.000Z")}
        got = {i.name: i for i in kit.skill_items(entries, uses)}
        self.assertEqual((got["used"].uses, got["used"].last, got["used"].flags), (2, T, []))
        self.assertEqual(got["idle"].flags, ["unused"])
        self.assertEqual(got["typed"].flags, [])  # not listed: it costs nothing while unused
        self.assertEqual(got["stray"].flags, ["problem"])
        self.assertEqual(got["stray"].note, "folder without SKILL.md")


class View(unittest.TestCase):
    def test_the_worst_flag_comes_first_and_unused_last(self) -> None:
        def item(name: str, flags: list[str], **kw: Any) -> dict[str, Any]:
            return {"kind": "hook", "name": name, "where": "", "uses": None, "last": None,
                    "runs": 3, "errors": 0, "p90_ms": None, "size": None, "note": "", "flags": flags,
                    **kw}  # fmt: skip

        items = [
            item("quiet", ["unused"], kind="mcp", uses=0, runs=None),
            item("slow-one", ["slow"], p90_ms=900),
            item("gone", ["missing"], note="/x/gone.py does not exist"),
            item("fine", []),
        ]
        kit_doc = {"at": 0.0, "window_days": 30, "transcripts": 4, "items": items}
        text = kit.render(kit_doc, 100.0)
        self.assertIn("4 items, 2 to fix, 1 unused, 4 transcripts of the last 30 days", text)
        self.assertLess(text.index("hook gone"), text.index("hook slow-one"))
        self.assertLess(
            text.index("To fix"), text.index("Unused in 30 days (a hint, not a verdict)")
        )
        self.assertIn("/x/gone.py does not exist", text)
        self.assertNotIn("fine:", text)
        empty = kit.render({**kit_doc, "items": [item("fine", [])]}, 100.0)
        self.assertIn("nothing fails, is missing or is slow", empty)


if __name__ == "__main__":
    unittest.main()

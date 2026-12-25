from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from claude_kit_audit import skills
from claude_kit_audit.paths import Roots
from claude_kit_audit.skills import Entry, Use
from helpers import HomeCase, rec, skill, write


class Frontmatter(unittest.TestCase):
    def test_plain_quoted_and_block_values(self) -> None:
        text = (
            "---\nname: x\ndescription: \"say \\\"hi\\\": now\"\nother: 'it''s'\nfolded: >\n  one\n"
            "  two\nlit: |\n  a\n  b\nnested:\n  key: v\n---\n# body\n"
        )
        meta, body = skills.frontmatter(text)
        self.assertEqual(meta["name"], "x")
        self.assertEqual(meta["description"], 'say "hi": now')
        self.assertEqual(meta["other"], "it's")
        self.assertEqual(meta["folded"], "one two")
        self.assertEqual(meta["lit"], "a\nb")
        self.assertEqual(body, "# body")

    def test_missing_or_unterminated(self) -> None:
        self.assertEqual(skills.frontmatter("# no front matter"), ({}, "# no front matter"))
        self.assertEqual(skills.frontmatter("---\nname: x\n")[0], {})

    def test_a_colon_in_a_plain_description_is_kept(self) -> None:
        meta = skills.frontmatter("---\ndescription: Pre-flight check: data.\n---\n")[0]
        self.assertEqual(meta["description"], "Pre-flight check: data.")


class Inventory(HomeCase):
    def test_kinds_names_and_listing(self) -> None:
        r = self.roots
        skill(r.claude, "planner", "Plan work in small steps.")
        skill(r.claude, "quiet", "Typed only.", "disable-model-invocation: true\n")
        (r.skills / "stray").mkdir()
        write(r.skills / "_archive" / "old" / "SKILL.md", "---\nname: old\ndescription: d\n---\n")
        write(r.commands / "dev" / "api.md", "---\ndescription: Design APIs\n---\nx")
        write(r.commands / "README.md", "index")
        write(r.commands / "bare.md", "no front matter")
        write(r.agents / "nested" / "agent.md", "---\nname: deep\ndescription: In a folder\n---\n")
        write(r.agents / "nameless.md", "---\ndescription: no name\n---\n")
        got = {e.name: e for e in skills.inventory(r)}
        self.assertEqual(
            set(got), {"planner", "quiet", "stray", "dev:api", "bare", "deep", "nameless"}
        )
        self.assertTrue(got["planner"].listed)
        self.assertEqual(
            got["planner"].listing_bytes, len(b"- planner: Plan work in small steps.\n")
        )
        self.assertFalse(got["quiet"].listed)
        self.assertEqual(got["quiet"].listing_bytes, 0)  # model invocation disabled: no cost
        self.assertEqual(got["stray"].problems, ["folder without SKILL.md"])
        self.assertTrue(got["bare"].listed)
        self.assertIn("no front matter", got["bare"].problems)
        self.assertEqual(got["deep"].kind, "agent")
        self.assertTrue(got["deep"].listed)
        self.assertFalse(got["nameless"].listed)
        self.assertTrue(got["nameless"].problems[0].startswith("not loaded"))

    def test_an_unreadable_agent_is_reported_not_fatal(self) -> None:
        r = self.roots
        locked = write(r.agents / "locked.md", "---\nname: vault\ndescription: d\n---\n")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o600)
        if os.access(locked, os.R_OK):
            self.skipTest("this user reads a file of mode 000")
        got = {e.name: e for e in skills.inventory(r)}
        self.assertEqual(set(got), {"locked"})  # its own name is in the file: the file name stands
        self.assertEqual(got["locked"].kind, "agent")
        self.assertFalse(got["locked"].listed)
        self.assertEqual(got["locked"].problems, ["unreadable: Permission denied"])

    def test_plugin_items_only_when_enabled(self) -> None:
        r = self.roots
        on, off = self.tmp / "p-on", self.tmp / "p-off"
        skill(on, "tool", "From a plugin.")
        skill(off, "other", "Disabled plugin.")
        write(r.settings, json.dumps({"enabledPlugins": {"on@m": True, "off@m": False}}))
        installed = {
            "plugins": {"on@m": [{"installPath": str(on)}], "off@m": [{"installPath": str(off)}]}
        }
        write(r.installed_plugins, json.dumps(installed))
        self.assertEqual({e.name: e.source for e in skills.inventory(r)}, {"on:tool": "on@m"})

    def test_identical_copies_list_once(self) -> None:
        r = self.roots
        write(r.commands / "go.md", "---\ndescription: same\n---\nx")
        write(r.commands / "golong.md", "---\ndescription: same\n---\nx")
        got = {e.name: e for e in skills.inventory(r)}
        self.assertTrue(got["go"].listed)
        self.assertFalse(got["golong"].listed)
        self.assertEqual(got["golong"].problems, ["identical copy of go: only one is listed"])

    def test_a_symlink_alias_is_named_as_one(self) -> None:
        r = self.roots
        write(r.commands / "build-all.md", "---\ndescription: Build\n---\nx")
        (r.commands / "ba.md").symlink_to(r.commands / "build-all.md")
        got = {e.name: e for e in skills.inventory(r)}
        self.assertEqual(
            got["build-all"].problems, ["same file as ba (a symlink): only one is listed"]
        )

    def test_the_config_folder_can_be_named(self) -> None:
        other = self.tmp / "elsewhere"
        skill(other, "moved", "Lives in another config folder.")
        os.environ["CLAUDE_CONFIG_DIR"] = str(other)
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        r = Roots.default()
        self.assertEqual(r.claude, other)
        self.assertEqual(r.claude_json, self.home / ".claude.json")  # none inside: the home's
        write(other / ".claude.json", "{}")
        self.assertEqual(Roots.default().claude_json, other / ".claude.json")
        self.assertEqual([e.name for e in skills.inventory(r)], ["moved"])
        self.assertEqual(Roots.default(str(self.roots.claude)).claude, self.roots.claude)


class Uses(HomeCase):
    def test_each_call_counts_once(self) -> None:
        call = {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "/planner"}}
        lines = [
            rec(timestamp="2026-03-10T00:00:00Z", message={"content": [call]}),
            rec(timestamp="2026-03-10T00:00:01Z", message={"content": [call]}),  # logged again
            rec(
                type="user",
                uuid="u1",
                timestamp="2026-03-11T00:00:00Z",
                message={"content": "<command-name>/standup</command-name> go"},
            ),
            rec(
                timestamp="2026-03-12T00:00:00Z",
                message={
                    "content": [
                        {"type": "tool_use", "id": "t2", "name": "Read",
                         "input": {"file_path": "/x/skills/g/SKILL.md"}},
                        {"type": "tool_use", "id": "t3", "name": "Agent",
                         "input": {"subagent_type": "deep"}},
                        {"type": "tool_use", "id": "t4", "name": "Read",
                         "input": {"file_path": "/other.md"}},
                    ]
                },
            ),
            "not json",
            "[1, 2]",
        ]  # fmt: skip
        got = skills.uses_in(lines, {"/x/skills/g/SKILL.md": "g"})
        self.assertEqual(sorted(n for n, _ in got), ["deep", "g", "planner", "standup"])

    def test_a_read_while_editing_is_not_a_use(self) -> None:
        def call(tid: str, name: str) -> dict[str, object]:
            return {
                "type": "tool_use",
                "id": tid,
                "name": name,
                "input": {"file_path": "/s/SKILL.md"},
            }

        lines = [
            rec(
                sessionId="a",
                timestamp="2026-03-10T00:00:00Z",
                message={"content": [call("1", "Read")]},
            ),
            rec(
                sessionId="a",
                timestamp="2026-03-10T00:00:01Z",
                message={"content": [call("2", "Edit")]},
            ),
            rec(
                sessionId="b",
                timestamp="2026-03-10T00:00:02Z",
                message={"content": [call("3", "Read")]},
            ),
        ]
        got = skills.uses_in(lines, {"/s/SKILL.md": "s"})
        self.assertEqual(got, [("s", "2026-03-10T00:00:02Z")])

    def test_only_records_that_can_hold_a_use_are_read(self) -> None:
        p = self.roots.projects / "proj" / "s.jsonl"
        call = {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "planner"}}
        write(
            p,
            rec(type="user", message={"content": "a plain message"})
            + "\n"
            + rec(timestamp="2026-03-10T00:00:00Z", message={"content": [call]})
            + "\n",
        )
        files = skills.transcript_files(self.roots.projects)
        self.assertEqual(files, [p])
        got = list(skills.transcript_lines(files))
        self.assertEqual(len(got), 1)
        self.assertIn('"name":"Skill"', got[0])

    def test_window_counters_and_refs(self) -> None:
        r = self.roots
        for n in ("hot", "old", "scripted", "counted", "cited"):
            skill(r.claude, n, f"{n} skill")
        write(
            r.skills / "hot" / "SKILL.md",
            "---\nname: hot\ndescription: hot skill\n---\nRun /cited.\n",
        )
        write(r.claude / "scripts" / "nightly.sh", 'claude -p "/scripted"\n')
        usage = {"skillUsage": {"counted": {"usageCount": 3, "lastUsedAt": 4102444800000}}}
        write(r.claude_json, json.dumps(usage))
        call = {"type": "tool_use", "id": "a", "name": "Skill", "input": {"skill": "hot"}}
        old = {"type": "tool_use", "id": "b", "name": "Skill", "input": {"skill": "old"}}
        lines = [
            rec(timestamp="2999-01-01T00:00:00Z", message={"content": [call]}),
            rec(timestamp="2000-01-01T00:00:00Z", message={"content": [old]}),
        ]
        entries = skills.inventory(r)
        uses, facts = skills.usage(r, entries, 30, lines=lines)
        self.assertEqual(uses["hot"].count, 1)
        self.assertEqual(uses["old"].count, 0)
        self.assertTrue(uses["old"].last.startswith("2000-01-01"))
        self.assertEqual((uses["counted"].count, uses["counted"].counter), (1, 3))
        self.assertEqual(uses["scripted"].refs, ["scripts/nightly.sh"])
        self.assertEqual(uses["cited"].refs, ["skill hot"])  # named by a skill in use
        self.assertEqual(facts["counters"], 1)
        found = {f.name: f.kind for f in skills.findings(entries, uses)}
        self.assertEqual(found, {"old": "unused"})

    def test_a_reference_needs_a_whole_name(self) -> None:
        pat = skills.ref_pattern("plan")
        self.assertTrue(pat.search("run /plan now"))
        self.assertTrue(pat.search("~/.claude/skills/plan/SKILL.md"))
        self.assertTrue(pat.search("see commands/plan.md"))
        self.assertFalse(pat.search("run /planner now"))
        self.assertFalse(pat.search("a/plan"))
        self.assertFalse(pat.search("/plan:deep"))


def entry(name: str, desc: str, kind: str = "skill", **kw: object) -> Entry:
    base = {"path": Path(f"/x/{name}"), "source": "local", "listed": True, "body_bytes": 100}
    return Entry(kind, name, description=desc, **{**base, **kw})  # type: ignore[arg-type]


class Findings(unittest.TestCase):
    def test_a_new_item_gets_a_grace_window(self) -> None:
        e = [entry("fresh", "Just installed."), entry("stale", "Never used.")]
        added = {"fresh": "2026-03-09", "stale": "2025-01-01"}
        found = {f.name: f.kind for f in skills.findings(e, {}, added, "2026-03-01")}
        self.assertEqual(found, {"fresh": "new", "stale": "unused"})

    def test_heavy_long_clash_and_similar(self) -> None:
        long_desc = "x" * 1100
        entries = [
            entry("big", "Does one large job.", body_bytes=9000),
            entry("wordy", long_desc),
            entry("lint", "Check the style of source files."),
            entry("pack:lint", "Something else entirely here.", source="pack@m"),
            entry("notes-a", "Draft release notes from merged commits since the last tag."),
            entry("notes-b", "Draft release notes from the merged commits since the last tag."),
        ]
        uses = {e.name: Use(count=2) for e in entries}
        by: dict[str, list[skills.Finding]] = {}
        for f in skills.findings(entries, uses):
            by.setdefault(f.kind, []).append(f)
        self.assertEqual(by["heavy"][0].bytes_saved, (9000 - skills.HEAVY_BODY) * 2)
        self.assertEqual(by["long"][0].detail, "1100 chars (over the 1024 spec limit)")
        self.assertEqual(by["clash"][0].name, "lint")
        self.assertEqual(by["similar"][0].name, "notes-a ~ notes-b")
        self.assertNotIn("unused", by)

    def test_similarity_ignores_filler_words(self) -> None:
        a = "Use this skill when the user wants to draft release notes"
        b = "Use this skill when the user wants to resize images"
        self.assertLess(skills.jaccard(skills.words(a), skills.words(b)), 0.1)
        self.assertEqual(skills.words("Running tests"), {"runn", "tests"})

    def test_a_disabled_skill_is_dormant_not_unused(self) -> None:
        e = [entry("typed", "Only typed.", listed=False)]
        self.assertEqual([f.kind for f in skills.findings(e, {})], ["dormant"])


class Audit(HomeCase):
    def test_the_document_and_the_report_agree(self) -> None:
        r = self.roots
        old = time.time() - 90 * 86400
        for p in (
            skill(r.claude, "used", "Resize and crop images for the web."),
            skill(r.claude, "idle", "Convert spreadsheets to plain text tables."),
            skill(r.claude, "typed", "Only when typed.", "disable-model-invocation: true\n"),
        ):
            os.utime(p, (old, old))
        call = {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "used"}}
        stamp = skills.iso(time.time() - 60) + ".000Z"
        write(
            r.projects / "proj" / "s.jsonl",
            rec(
                timestamp=stamp, message={"content": [call, {"type": "text", "text": "SECRETWORD"}]}
            )
            + "\n",
        )
        doc = skills.audit(r)
        by = {e["name"]: e for e in doc["entries"]}
        self.assertEqual(by["used"]["use"]["count"], 1)
        self.assertEqual(by["typed"]["listing_bytes"], 0)
        self.assertEqual(by["idle"]["listing_tokens_estimate"], by["idle"]["listing_bytes"] // 4)
        self.assertEqual(doc["totals"]["listed"], 2)
        self.assertEqual(
            doc["totals"]["listing_bytes"],
            by["used"]["listing_bytes"] + by["idle"]["listing_bytes"],
        )
        self.assertEqual(
            {f["name"]: f["kind"] for f in doc["findings"]}, {"idle": "unused", "typed": "dormant"}
        )
        text = skills.report(doc)
        self.assertIn("3 items, 2 listed in every session", text)
        self.assertIn("tokens (estimate)", text)
        self.assertNotIn("SECRETWORD", text + json.dumps(doc))
        self.assertIn("... 2 more", skills.report(doc, top=1))

    def test_the_audit_writes_nothing(self) -> None:
        skill(self.roots.claude, "used", "Resize images.")
        before = sorted(str(p) for p in self.tmp.rglob("*"))
        skills.audit(self.roots)
        self.assertEqual(sorted(str(p) for p in self.tmp.rglob("*")), before)


class Overlap(HomeCase):
    def test_clash_and_closest(self) -> None:
        r = self.roots
        skill(r.claude, "resize", "Resize and crop images for the web.")
        skill(r.claude, "tables", "Convert spreadsheets to plain text tables.")
        cand = skill(self.tmp / "cand", "resize", "Resize, crop and compress images for the web.")
        d = skills.overlap(cand.parent, r)
        self.assertEqual([c["name"] for c in d["clashes"]], ["resize"])
        self.assertEqual(d["closest"][0]["name"], "resize")
        self.assertIn("name is taken", d["verdict"])
        text = skills.overlap_text(d)
        self.assertIn("NAME CLASH: skill resize (local)", text)
        self.assertIn("tokens (estimate)", text)

    def test_verdict_tiers(self) -> None:
        r = self.roots
        skill(r.claude, "resize", "Resize and crop images for the web.")
        near = skill(self.tmp / "a", "shrink", "Resize and crop web images.")
        far = skill(self.tmp / "b", "ledger", "Reconcile bank statements against invoices.")
        self.assertIn("overlaps resize", skills.overlap(near.parent, r)["verdict"])
        self.assertEqual(skills.overlap(far.parent, r)["verdict"], "no close overlap measured.")

    def test_a_pack_names_its_skills_or_takes_the_only_one(self) -> None:
        pack = self.tmp / "pack"
        skill(pack / "one", "alpha", "First.")
        self.assertEqual(skills.overlap(pack, self.roots)["name"], "alpha")
        skill(pack / "two", "beta", "Second.")
        d = skills.overlap(pack, self.roots)
        self.assertIn("2 skills inside", d["error"])
        self.assertEqual(d["inside"], ["one/skills/alpha", "two/skills/beta"])
        self.assertIn("no such SKILL.md", skills.overlap(self.tmp / "none.md", self.roots)["error"])


if __name__ == "__main__":
    unittest.main()

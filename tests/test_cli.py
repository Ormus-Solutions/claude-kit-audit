"""The whole command on an invented home: what the README shows is what these tests prove."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from typing import Any

import demo_home
from claude_kit_audit import cli
from claude_kit_audit.paths import cache_dir
from helpers import HomeCase


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


class DemoHome(HomeCase):
    def setUp(self) -> None:
        super().setUp()
        demo_home.build(self.home)

    def files(self) -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(self.home.rglob("*")) if p.is_file()}

    def test_skills_reports_the_unused_the_free_and_the_overlapping(self) -> None:
        code, text = run("skills", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(text)
        by = {e["name"]: e for e in doc["entries"]}
        self.assertEqual(by["release-notes"]["use"]["count"], 2)
        self.assertEqual(by["standup"]["use"]["count"], 1)  # a typed command
        self.assertEqual(by["schema-reviewer"]["use"]["count"], 1)  # an Agent call
        self.assertEqual(by["changelog-draft"]["use"]["count"], 0)
        self.assertFalse(by["deploy-checklist"]["listed"])
        self.assertEqual(by["deploy-checklist"]["listing_bytes"], 0)
        self.assertGreater(by["deploy-checklist"]["body_bytes"], 0)
        kinds = {(f["kind"], f["name"]) for f in doc["findings"]}
        self.assertEqual(
            kinds,
            {
                ("unused", "changelog-draft"),
                ("similar", "changelog-draft ~ release-notes"),
                ("dormant", "deploy-checklist"),
            },
        )
        self.assertEqual(
            [(o["a"], o["b"]) for o in doc["overlaps"]], [("changelog-draft", "release-notes")]
        )
        self.assertEqual(doc["bytes_per_token"], 4)
        code, table = run("skills")
        self.assertEqual(code, 0)
        self.assertIn("5 items, 4 listed in every session", table)
        self.assertIn("changelog-draft ~ release-notes", table)
        self.assertIn("tokens (estimate)", table)

    def test_kit_reports_the_slow_and_the_failing_hook(self) -> None:
        code, text = run("kit", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(text)
        by: dict[str, Any] = {f"{i['kind']} {i['name']}": i for i in doc["items"]}
        self.assertEqual(len(by), 11)
        slow, failing = by["hook lint-guard.py"], by["hook format-check.sh"]
        self.assertEqual((slow["flags"], slow["runs"], slow["p90_ms"]), (["slow"], 8, 900))
        self.assertEqual(
            (failing["flags"], failing["runs"], failing["errors"]), (["failing"], 10, 4)
        )
        self.assertEqual(failing["note"], "newest error: exit 2")
        self.assertEqual((by["mcp tracker"]["uses"], by["mcp tracker"]["flags"]), (2, []))
        self.assertEqual(by["skill changelog-draft"]["flags"], ["unused"])
        self.assertEqual(by["skill deploy-checklist"]["flags"], [])
        self.assertEqual(by["doc release-guide.md"]["uses"], 1)
        self.assertEqual(by["doc oncall-notes.md"]["flags"], ["unused"])
        code, table = run("kit")
        self.assertEqual(code, 0)
        self.assertIn("11 items, 2 to fix, 2 unused, 2 transcripts of the last 30 days", table)
        self.assertIn("failing          hook format-check.sh: 10 runs, 4 errors", table)
        self.assertIn("slow             hook lint-guard.py: 8 runs, p90 900 ms", table)

    def test_no_transcript_text_reaches_the_output_or_the_cache(self) -> None:
        marker = demo_home.MARKER
        self.assertTrue(any(marker.encode() in b for b in self.files().values()))  # it is there
        shown = "".join(
            run(*argv)[1]
            for argv in (["skills"], ["skills", "--json", "--all"], ["kit"], ["kit", "--json"])
        )
        self.assertNotIn(marker, shown)
        cache = cache_dir() / "scan.json"
        self.assertTrue(cache.is_file())
        self.assertNotIn(marker, cache.read_text())

    def test_the_home_is_not_changed(self) -> None:
        before = self.files()
        for argv in (["skills"], ["kit"], ["kit", "--force"]):
            run(*argv)
        self.assertEqual(self.files(), before)
        written = sorted(p.name for p in cache_dir().iterdir())
        self.assertEqual(written, ["scan.json"])

    def test_overlap_of_a_candidate(self) -> None:
        cand = self.tmp / "cand" / "release-notes"
        demo_home.write(
            cand / "SKILL.md",
            "---\nname: release-notes\ndescription: Draft release notes from merged commits.\n---\nx\n",
        )
        code, text = run("skills", "overlap", str(cand))
        self.assertEqual(code, 0)
        self.assertIn("NAME CLASH: skill release-notes (local)", text)
        self.assertIn("verdict: the name is taken", text)
        code, text = run("skills", "overlap", str(self.tmp / "nothing"), "--json")
        self.assertEqual(code, 1)
        self.assertIn("no such SKILL.md", json.loads(text)["error"])

    def test_a_named_config_folder_and_an_empty_one(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        code, text = run("kit", "--config-dir", str(empty))
        self.assertEqual(code, 0)
        self.assertIn("Kit: 1 items", text)  # only the MCP server of the home's .claude.json
        code, text = run("skills", "--config-dir", str(empty))
        self.assertEqual(code, 0)
        self.assertIn("0 items, 0 listed", text)

    def test_a_bad_window_is_refused(self) -> None:
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            run("kit", "--days", "0")


class DemoHomeGuard(HomeCase):
    """demo_home.py writes over two files: it must not do that to a home it did not make."""

    def refused(self) -> str:
        with self.assertRaises(SystemExit) as stop:
            demo_home.build(self.home)
        return str(stop.exception)

    def test_a_config_folder_of_someone_else_is_refused(self) -> None:
        settings = demo_home.write(self.roots.settings, '{"mine": true}\n')
        state = demo_home.write(self.home / ".claude.json", '{"mine": true}\n')
        self.assertIn("not a demo home", self.refused())
        self.assertEqual(settings.read_text(), '{"mine": true}\n')
        self.assertEqual(state.read_text(), '{"mine": true}\n')
        self.assertFalse((self.roots.claude / "skills").exists())  # nothing was written

    def test_a_claude_json_beside_an_empty_folder_is_refused(self) -> None:
        state = demo_home.write(self.home / ".claude.json", '{"mine": true}\n')
        self.assertIn("not a demo home", self.refused())
        self.assertEqual(state.read_text(), '{"mine": true}\n')

    def test_a_new_folder_and_its_own_demo_home_are_written(self) -> None:
        fresh = self.tmp / "fresh"
        for _ in range(2):  # the second run finds the home of the first and writes it again
            claude = demo_home.build(fresh)
            self.assertEqual(claude, fresh / ".claude")
            self.assertTrue((claude / "projects/-demo-project/session-a.jsonl").is_file())


if __name__ == "__main__":
    unittest.main()

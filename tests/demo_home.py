#!/usr/bin/env python3
"""Build a small invented Claude Code home, for the tests and for the sample output in the README.

    python3 tests/demo_home.py /tmp/demo-home
    HOME=/tmp/demo-home claude-kit-audit kit

It holds three skills (one in use, one unused with a description close to the first, one with
model invocation disabled), one command, one agent, two hooks (one slow, one failing), one MCP
server, one rule, two docs, and two transcripts. Every message text in the transcripts carries
MARKER, so a test can prove that no transcript text reaches the output. Beside the .claude folder
it writes candidates/notes-writer, a skill that is not installed, for `skills overlap`.

It writes over .claude/settings.json and .claude.json of the folder you name. So it refuses, and
writes nothing, when that folder holds a .claude folder with something in it, or a .claude.json,
and no .claude/projects/-demo-project: that is not a home this script made. Never name a real home.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MARKER = "PINEAPPLEMARKER"
SLOW_HOOK = "python3 ~/.claude/hooks/lint-guard.py"
FAILING_HOOK = "bash ~/.claude/hooks/format-check.sh"
DEMO_PROJECT = "projects/-demo-project"  # the sign of a home that this script made


def write(p: Path, text: str, age_days: float = 90) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    when = time.time() - age_days * 86400
    os.utime(p, (when, when))
    return p


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def line(rec: dict[str, Any]) -> str:
    return json.dumps(rec, separators=(",", ":")) + "\n"  # compact, as Claude Code writes it


def tool(ts: float, tid: str, name: str, inp: dict[str, Any], session: str = "s1") -> str:
    content = [
        {"type": "text", "text": f"assistant words {MARKER}"},
        {"type": "tool_use", "id": tid, "name": name, "input": inp},
    ]
    return line(
        {
            "type": "assistant",
            "sessionId": session,
            "timestamp": stamp(ts),
            "message": {"role": "assistant", "content": content},
        }
    )


def said(ts: float, uuid: str, text: str, session: str = "s1") -> str:
    return line(
        {
            "type": "user",
            "uuid": uuid,
            "sessionId": session,
            "timestamp": stamp(ts),
            "message": {"role": "user", "content": text},
        }
    )


def hook(ts: float, kind: str, command: str, event: str, ms: int, code: int = 0) -> str:
    att = {
        "type": kind,
        "hookName": event,
        "hookEvent": event,
        "stdout": f"hook output {MARKER}",
        "stderr": f"hook error text {MARKER}" if code else "",
        "exitCode": code,
        "command": command,
        "durationMs": ms,
    }
    return line({"type": "attachment", "timestamp": stamp(ts), "attachment": att})


def not_ours(home: Path) -> bool:
    """True when `home` holds a .claude folder with something in it, or a .claude.json, and the
    transcripts folder that only this script writes is not there."""
    claude = home / ".claude"
    if (claude / DEMO_PROJECT).is_dir():
        return False
    empty = claude.is_dir() and not any(claude.iterdir())
    return (home / ".claude.json").exists() or (claude.exists() and not empty)


def build(home: Path, now: float | None = None) -> Path:
    """Write the invented home under `home` and return its .claude folder. Exit, with nothing
    written, when `home` holds a config that this script did not make."""
    now = time.time() if now is None else now
    claude = home / ".claude"
    if not_ours(home):
        sys.exit(
            f"demo_home: {home} holds a .claude folder or a .claude.json that is not a demo home "
            "(no .claude/projects/-demo-project). Nothing was written. Name a new folder."
        )
    skill = "---\nname: {0}\ndescription: {1}\n{2}---\n# {0}\n\nSteps for {0}.\n"
    write(
        claude / "skills/release-notes/SKILL.md",
        skill.format(
            "release-notes",
            "Draft release notes from the merged commits since the last version tag.",
            "",
        ),
    )
    write(
        claude / "skills/changelog-draft/SKILL.md",
        skill.format(
            "changelog-draft",
            "Draft a changelog and release notes from merged commits since the last version tag.",
            "",
        ),
    )
    write(
        home / "candidates/notes-writer/SKILL.md",
        skill.format(
            "notes-writer",
            "Write release notes from the merged commits since the last version tag.",
            "",
        ),
    )
    write(
        claude / "skills/deploy-checklist/SKILL.md",
        skill.format(
            "deploy-checklist",
            "Walk through the deploy checklist before a production release.",
            "disable-model-invocation: true\n",
        ),
    )
    write(
        claude / "commands/standup.md",
        "---\ndescription: Summarize what changed in the repository since yesterday.\n---\nGo.\n",
    )
    write(
        claude / "agents/schema-reviewer.md",
        "---\nname: schema-reviewer\ndescription: Reviews database schema changes for "
        "missing indexes and unsafe migrations.\n---\nReview the schema.\n",
    )
    write(claude / "hooks/lint-guard.py", "print('ok')\n")
    write(claude / "hooks/format-check.sh", "exit 0\n")
    write(claude / "rules/style.md", "# Style\n\nShort sentences. No filler.\n")
    write(claude / "docs/release-guide.md", "# Release guide\n\nTag, build, publish.\n")
    write(claude / "docs/oncall-notes.md", "# On-call notes\n\nWho to page.\n")
    settings = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": SLOW_HOOK}]}
            ],
            "PostToolUse": [
                {"matcher": "Edit", "hooks": [{"type": "command", "command": FAILING_HOOK}]}
            ],
        }
    }
    write(claude / "settings.json", json.dumps(settings, indent=2))
    servers = {"mcpServers": {"tracker": {"command": "tracker-mcp", "args": []}}}
    write(home / ".claude.json", json.dumps(servers, indent=2))

    t = now - 3600
    a = [
        said(t, "u1", f"please write the notes {MARKER}"),
        said(t + 1, "u2", f"<command-name>/standup</command-name> {MARKER}"),
        tool(t + 2, "toolu_01", "Skill", {"skill": "release-notes"}),
        tool(t + 3, "toolu_02", "Read", {"file_path": str(claude / "docs/release-guide.md")}),
        tool(t + 4, "toolu_03", "mcp__tracker__list_items", {"query": f"open {MARKER}"}),
        tool(t + 5, "toolu_04", "Bash", {"command": f"echo {MARKER}"}),
    ]
    a += [hook(t + 10 + i, "hook_success", SLOW_HOOK, "PreToolUse", 620 + 40 * i) for i in range(8)]
    b = [
        said(t + 100, "u3", f"second session {MARKER}", "s2"),
        tool(t + 101, "toolu_05", "Skill", {"skill": "release-notes"}, "s2"),
        tool(t + 102, "toolu_06", "mcp__tracker__list_items", {"query": "closed"}, "s2"),
        tool(t + 103, "toolu_07", "Agent", {"subagent_type": "schema-reviewer"}, "s2"),
    ]
    b += [hook(t + 110 + i, "hook_success", FAILING_HOOK, "PostToolUse", 30) for i in range(6)]
    b += [
        hook(t + 120 + i, "hook_non_blocking_error", FAILING_HOOK, "PostToolUse", 35, 2)
        for i in range(4)
    ]
    project = claude / DEMO_PROJECT
    write(project / "session-a.jsonl", "".join(a), age_days=0)
    write(project / "session-b.jsonl", "".join(b), age_days=0)
    return claude


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(build(Path(sys.argv[1])))

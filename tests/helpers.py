"""What the tests share: a temporary home, and the builders of invented files and records."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from claude_kit_audit.paths import Roots

TS = "2026-03-10T10:00:00.000Z"


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def skill(root: Path, name: str, desc: str, extra: str = "", body: str = "body") -> Path:
    text = f"---\nname: {name}\ndescription: {desc}\n{extra}---\n{body}\n"
    return write(root / "skills" / name / "SKILL.md", text)


def rec(**kw: object) -> str:
    return json.dumps(kw, separators=(",", ":"))


def tool_line(name: str, inp: dict[str, Any], ts: str = TS) -> bytes:
    content = [
        {"type": "text", "text": "words of the session that the scan never keeps"},
        {"type": "tool_use", "id": "toolu_1", "name": name, "input": inp},
    ]
    return rec(
        type="assistant", timestamp=ts, message={"role": "assistant", "content": content}
    ).encode()


def hook_line(
    kind: str, command: str, ms: int | str, event: str = "PreToolUse", ts: str = TS, **extra: Any
) -> bytes:
    att = {
        "type": kind,
        "hookName": event,
        "hookEvent": event,
        "stdout": "",
        "stderr": "",
        "exitCode": 0,
        "command": command,
        "durationMs": ms,
        **extra,
    }
    return rec(type="attachment", timestamp=ts, attachment=att).encode()


class HomeCase(unittest.TestCase):
    """A test with a home, a cache folder and a config folder of its own, and no CLAUDE_CONFIG_DIR."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {"HOME": str(self.home), "XDG_CACHE_HOME": str(self.tmp / "cache")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.roots = Roots.default()
        self.roots.claude.mkdir()

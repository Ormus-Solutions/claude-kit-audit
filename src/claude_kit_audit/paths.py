"""Where the audit looks, and small helpers both views share. Every path is worked out when it is
asked for, so HOME, CLAUDE_CONFIG_DIR and XDG_CACHE_HOME are honoured at run time."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Roots:
    """The two places a Claude Code set-up lives in: the config folder and the .claude.json file."""

    claude: Path
    claude_json: Path

    @classmethod
    def default(cls, config_dir: str | None = None) -> Roots:
        """`config_dir`, else CLAUDE_CONFIG_DIR, else ~/.claude. With a config folder of its own,
        .claude.json is read from inside it when it is there, else from the home folder."""
        home = Path.home()
        named = config_dir or os.environ.get("CLAUDE_CONFIG_DIR")
        if not named:
            return cls(home / ".claude", home / ".claude.json")
        claude = Path(named).expanduser()
        inside = claude / ".claude.json"
        return cls(claude, inside if inside.is_file() else home / ".claude.json")

    @property
    def skills(self) -> Path:
        return self.claude / "skills"

    @property
    def commands(self) -> Path:
        return self.claude / "commands"

    @property
    def agents(self) -> Path:
        return self.claude / "agents"

    @property
    def projects(self) -> Path:
        return self.claude / "projects"

    @property
    def settings(self) -> Path:
        return self.claude / "settings.json"

    @property
    def installed_plugins(self) -> Path:
        return self.claude / "plugins" / "installed_plugins.json"

    @property
    def rules(self) -> Path:
        return self.claude / "rules"

    @property
    def docs(self) -> Path:
        return self.claude / "docs"


def cache_dir() -> Path:
    """The user cache folder of this tool: $XDG_CACHE_HOME/claude-kit-audit, else under ~/.cache."""
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "claude-kit-audit"


def load_json(path: Path) -> dict[str, Any]:
    """The JSON object in `path`, or {} when the file is missing, unreadable or not an object."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_atomic(f: Path, data: Any) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, ensure_ascii=False)
        os.replace(tmp, f)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def parse_ts(v: Any) -> float | None:
    """Seconds since 1970 of an ISO 8601 text or a number, or None. Pure."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp()


def age(ts: float | None, now: float) -> str:
    if ts is None:
        return "?"
    s = max(0, now - ts)
    if s < 60:
        return "<1m"
    if s < 3600:
        return f"{int(s // 60)}m"
    if s < 86400:
        return f"{int(s // 3600)}h"
    return f"{int(s // 86400)}d"

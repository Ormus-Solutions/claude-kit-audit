"""The kit view: one list of what a Claude Code set-up holds, each with its use, its errors and
its speed in the window.

  hooks                      settings.json; runs, errors and time from the transcripts
  plugins                    plugins/installed_plugins.json and enabledPlugins
  MCP servers                .claude.json (user scope); tool calls from the transcripts
  skills, commands, agents   the skills view's rows (see skills.py)
  rules                      rules/*.md: loaded into every session, so their size counts
  docs                       docs/**/*.md: Read calls and shell reads from the transcripts

The transcripts (<config>/projects/*/**/*.jsonl) are read only for tool names, the targets of Skill
calls, the paths of Markdown files under a docs/ folder, and the hook records' command, event,
exit code and time: never a message's words, and never a hook's output.

Flags, worst first: missing (a file it runs is gone), failing (errors, and hook runs cut at their
time limit), slow (a hook's 90th percentile above the limit of its event), problem (the skills
view names one), unused (no use in the window). A hook that prints nothing can go unrecorded in
the transcripts, so unused is a hint, not a verdict. Nothing here changes the set-up.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
import time
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from claude_kit_audit import skills
from claude_kit_audit.paths import Roots, age, cache_dir, load_json, parse_ts, write_atomic

WINDOW_DAYS = 30
MS_KEEP = 400  # hook times kept per command, event and file, for the percentile
RECENT_DAYS = 7  # a hook is judged on these days: an error that stopped is not a flag
SCAN_V = 1  # the shape of a cached count; another shape is read again from the start
SLOW_MS = {"PreToolUse": 500, "PostToolUse": 500, "UserPromptSubmit": 1000}
SLOW_DEFAULT = 3000
# failing: FAIL_MANY errors, or FAIL_MIN errors that are more than FAIL_SHARE of the runs
FAIL_SHARE = 0.05
FAIL_MIN = 3
FAIL_MANY = 20
FLAGS = ("missing", "failing", "slow", "problem", "unused")
POOL_FROM = 32  # files to read from which the scan uses worker processes

TS = re.compile(rb'"timestamp":"([^"]+)"')
TOOL = re.compile(
    rb'"type":"tool_use","id":"[^"]*","name":"([^"]+)","input":\{'
    rb'(?:"(file_path|skill|command)":"((?:[^"\\]|\\.)*)")?'
)
DOC_IN_COMMAND = re.compile(r"(?:~|\$HOME|\$\{HOME\}|/)[\w./-]*/docs/[\w./-]+\.md")
PATHISH = re.compile(
    r"(?<![^\s\"'=])(?:~|\$HOME|\$\{HOME\}|/)[^\s'\";|&<>]*\.(?:py|sh|mjs|js|ts|rb)\b"
)


def scan_cache_path() -> Path:
    return cache_dir() / "scan.json"


# ---------------------------------------------------------------- the transcript scan

# A record that copies a request sent to the model: its tool calls are old ones, counted already
# in their own assistant lines.
BLOB = b'{"type":"api-request-blob"'
CHUNK = 64 * 1024 * 1024  # bytes read at a time
HEAD = 1024  # bytes hashed to see that a file was rewritten, not grown
NO_DAY = ""  # a record with no time: kept, but in no window
# cut: runs that Claude Code cancelled at their time limit; ms: the times by event
EMPTY_HOOK = {"ok": 0, "err": 0, "cut": 0, "block": 0, "ms": {}, "last": 0.0, "event": "",
              "error": "", "error_at": 0.0}  # fmt: skip


def empty_agg() -> dict[str, Any]:
    return {"tools": {}, "reads": {}, "skills": {}, "hooks": {}}


def empty_hook() -> dict[str, Any]:
    return json.loads(json.dumps(EMPTY_HOOK))


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).date().isoformat() if ts else NO_DAY


def bump(table: dict[str, list[float]], key: str, ts: float) -> None:
    row = table.setdefault(key, [0, 0.0])
    row[0] += 1
    row[1] = max(row[1], ts)


def expand_path(token: str) -> Path:
    home = str(Path.home())
    t = token.replace("${HOME}", home).replace("$HOME", home)
    return Path(home + t[1:]) if t.startswith("~/") else Path(t)


def is_doc(path: str) -> bool:
    return path.endswith(".md") and "/docs/" in path


def hook_record(line: bytes, ts: float, agg: dict[str, Any]) -> None:
    """Count one hook record: its kind, command, event, exit code and time. Its stdout and stderr
    are never kept."""
    try:
        rec = json.loads(line)
    except ValueError:
        return
    a = rec.get("attachment") if isinstance(rec, dict) else None
    if not isinstance(a, dict):
        return
    kind, command = a.get("type"), a.get("command")
    if not isinstance(kind, str) or not isinstance(command, str) or not command:
        return
    h = agg["hooks"].setdefault(command, empty_hook())
    if kind == "hook_success":
        h["ok"] += 1
    elif kind == "hook_non_blocking_error":
        h["err"] += 1
        if ts >= h["error_at"]:
            code = a.get("exitCode")
            h["error"] = f"exit {code}" if isinstance(code, int) else "error"
            h["error_at"] = ts
    elif kind == "hook_blocking_error":
        h["block"] += 1
    elif kind == "hook_cancelled" and a.get("timedOut") is True:
        h["cut"] += 1  # the person waited until the time limit; a cancel by a person is no error
    else:
        return
    h["last"] = max(h["last"], ts)
    h["event"] = str(a.get("hookEvent") or h["event"])
    ms = a.get("durationMs")
    times = h["ms"].setdefault(h["event"], [])
    # The time of a cut run is the time limit, not the hook's own speed: it is left out.
    if kind != "hook_cancelled" and isinstance(ms, int | str) and len(times) < MS_KEEP:
        with contextlib.suppress(ValueError):
            times.append(int(ms))


def scan_lines(lines: Iterable[bytes]) -> dict[str, Any]:
    """The counts of transcript lines, by the day of each record: tool names, Skill names, the
    docs read (by a Read call or named in a shell command), hook runs. Only an assistant's own tool
    calls count, not the copies in a request blob. Pure."""
    days: dict[str, Any] = {}
    for line in lines:
        if line.startswith(BLOB):
            continue
        is_tool = b'"tool_use"' in line
        is_hook = b'"type":"hook_' in line
        if not is_tool and not is_hook:
            continue
        m = TS.search(line)
        ts = (parse_ts(m.group(1).decode()) if m else None) or 0.0
        agg = days.setdefault(day_of(ts), empty_agg())
        if is_hook:
            hook_record(line, ts, agg)
        if is_tool:
            for tm in TOOL.finditer(line):
                name = tm.group(1).decode(errors="replace")
                bump(agg["tools"], name, ts)
                if tm.group(2) and tm.group(3):
                    target = tm.group(3).decode(errors="replace")
                    with contextlib.suppress(ValueError):
                        target = json.loads(f'"{target}"')
                    if name == "Read" and tm.group(2) == b"file_path":
                        if is_doc(target):
                            bump(agg["reads"], str(expand_path(target)), ts)
                    elif name == "Skill" and tm.group(2) == b"skill":
                        bump(agg["skills"], target, ts)
                    elif name == "Bash" and tm.group(2) == b"command":
                        for doc in set(DOC_IN_COMMAND.findall(target)):  # cat, sed -n, head
                            bump(agg["reads"], str(expand_path(doc)), ts)
    return {day: agg for day, agg in days.items() if any(agg.values())}


def head_of(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha1(f.read(HEAD)).hexdigest()


def scan_file(path: str, offset: int) -> tuple[str, int, dict[str, Any] | None, str]:
    """(path, the new offset, the counts by day, the head's hash) of the whole lines after
    `offset`, read in chunks; a cut last line waits for the next scan. A file that cannot be read
    gives None: its old counts stay."""
    days: dict[str, Any] = {}
    try:
        head = head_of(path)
        with open(path, "rb") as f:
            f.seek(offset)
            rest = b""
            while chunk := f.read(CHUNK):
                data = rest + chunk
                end = data.rfind(b"\n") + 1
                merge_days(days, scan_lines(data[:end].splitlines()))
                offset += end
                rest = data[end:]
    except OSError:
        return path, offset, None, ""
    return path, offset, days, head


def merge(into: dict[str, Any], add: dict[str, Any]) -> dict[str, Any]:
    """Add the counts of `add` to `into` (in place, and returned). A hook's error is the one of
    its newest error, whatever the order of the merge. Pure but for `into`."""
    for part in ("tools", "reads", "skills"):
        for k, (n, last) in add[part].items():
            row = into[part].setdefault(k, [0, 0.0])
            row[0] += n
            row[1] = max(row[1], last)
    for k, h in add["hooks"].items():
        cur = into["hooks"].setdefault(k, empty_hook())
        for n in ("ok", "err", "cut", "block"):
            cur[n] += h[n]
        for event, ms in h["ms"].items():
            cur["ms"][event] = (cur["ms"].get(event, []) + ms)[-MS_KEEP * 4 :]
        if h.get("error") and h.get("error_at", 0.0) >= cur.get("error_at", 0.0):
            cur["error"], cur["error_at"] = h["error"], h.get("error_at", 0.0)
        if h["last"] >= cur["last"]:
            cur["event"] = h["event"] or cur["event"]
        cur["last"] = max(cur["last"], h["last"])
    return into


def merge_days(into: dict[str, Any], add: dict[str, Any]) -> dict[str, Any]:
    for day, agg in add.items():
        merge(into.setdefault(day, empty_agg()), agg)
    return into


def transcripts(root: Path, now: float, days: int = WINDOW_DAYS) -> dict[str, tuple[int, float]]:
    """path -> (size, mtime) of each transcript changed in the window, subagents' too. A file
    not changed in the window holds no record of it."""
    cut = now - days * 86400
    out: dict[str, tuple[int, float]] = {}
    for p in root.glob("*/**/*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime >= cut:
            out[str(p)] = (st.st_size, st.st_mtime)
    return out


def good_entry(e: Any) -> bool:
    return (
        isinstance(e, dict)
        and e.get("v") == SCAN_V
        and isinstance(e.get("offset"), int)
        and isinstance(e.get("days"), dict)
        and isinstance(e.get("head"), str)
    )


def window_total(entries: dict[str, Any], now: float, days: int = WINDOW_DAYS) -> dict[str, Any]:
    """The counts of the days in the window, over every file, and `recent`: the hooks of the last
    RECENT_DAYS, on which they are judged. Pure."""
    first, late = day_of(now - days * 86400), day_of(now - RECENT_DAYS * 86400)
    total, recent = empty_agg(), empty_agg()
    for e in entries.values():
        for day, agg in e["days"].items():
            if day != NO_DAY and day >= first:
                merge(total, agg)
                if day >= late:
                    merge(recent, {**empty_agg(), "hooks": agg["hooks"]})
    total["files"], total["recent"] = len(entries), recent["hooks"]
    return total


def scan(
    now: float, root: Path, cache: Path | None = None, days: int = WINDOW_DAYS, workers: int = 8
) -> dict[str, Any]:
    """The counts of the window, over every transcript changed in it. Per file the cache keeps the
    offset read, the hash of its head and its counts by day, so a scan reads only what was added;
    a file that shrank or whose head changed is read again from the start."""
    f = cache or scan_cache_path()
    try:
        old = json.loads(f.read_text())["files"]
        if not isinstance(old, dict):
            old = {}
    except (OSError, ValueError, KeyError, TypeError):
        old = {}
    keep: dict[str, Any] = {}
    todo: list[tuple[str, int]] = []
    for path, (size, _) in transcripts(root, now, days).items():
        prev = old.get(path)
        if prev is None or not good_entry(prev):
            prev = None
        if prev is not None and prev["offset"] == size:
            keep[path] = prev
            continue
        if prev is not None and prev["offset"] < size:
            try:
                same = head_of(path) == prev["head"]
            except OSError:  # unreadable now: the old counts stay, read it next time
                keep[path] = prev
                continue
            if same:
                keep[path] = prev
                todo.append((path, prev["offset"]))
                continue
        keep[path] = {"v": SCAN_V, "offset": 0, "days": {}, "head": ""}
        todo.append((path, 0))
    if todo:
        paths, offsets = zip(*todo, strict=True)
        if workers > 1 and len(todo) >= POOL_FROM:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(scan_file, paths, offsets, chunksize=16))
        else:
            results = [scan_file(p, o) for p, o in todo]
        for path, offset, got, head in results:
            if got is None:  # unreadable now: the old counts stay, read it next time
                if not keep[path]["head"]:
                    del keep[path]
                continue
            merged = merge_days(keep[path]["days"], got)
            keep[path] = {"v": SCAN_V, "offset": offset, "days": merged, "head": head}
    write_atomic(f, {"at": now, "files": keep})
    return window_total(keep, now, days)


# ---------------------------------------------------------------- the kit


@dataclass
class Item:
    kind: str
    name: str
    where: str
    uses: int | None = None  # None: this kind has no count of use
    last: float | None = None
    runs: int | None = None
    errors: int = 0
    p90_ms: int | None = None
    size: int | None = None
    note: str = ""
    flags: list[str] = field(default_factory=list)


def p90(ms: list[int]) -> int | None:
    if not ms:
        return None
    s = sorted(ms)
    return s[min(len(s) - 1, int(len(s) * 0.9))]


def missing_file(command: str) -> str:
    """The first script path in a hook command that does not exist, or "". A path with a variable
    other than HOME (a plugin's or a project's root) is not judged, also when the variable stands
    in quotes right before it. Pure but for the file system."""
    for m in PATHISH.finditer(command):
        token = m.group(0)
        before = command[: m.start()]
        if "${" in token.replace("${HOME}", ""):
            continue
        if before[-1:] in "\"'" and before[-2:-1].strip():  # "$SOME_ROOT"/hooks/x.sh
            continue
        if not expand_path(token).exists():
            return token
    return ""


def hook_items(
    settings: dict[str, Any], hooks: dict[str, Any], recent: dict[str, Any] | None = None
) -> list[Item]:
    """One item per hook command of settings.json, then each other command seen in the
    transcripts (a plugin's or a project's hooks), judged on `recent` (left out: on `hooks`).
    Pure but for the file system."""
    late = hooks if recent is None else recent
    out: list[Item] = []
    seen: set[str] = set()
    table = settings.get("hooks")
    for event, groups in (table if isinstance(table, dict) else {}).items():
        for g in groups if isinstance(groups, list) else []:
            for h in g.get("hooks", []) if isinstance(g, dict) else []:
                cmd = h.get("command") if isinstance(h, dict) else None
                if not isinstance(cmd, str) or cmd in seen:
                    continue
                seen.add(cmd)
                gone = missing_file(cmd)
                out.append(
                    hook_item(cmd, str(event), hooks.get(cmd), gone, "settings", late.get(cmd, {}))
                )
    for cmd, h in hooks.items():
        if cmd not in seen:
            event = str(h.get("event") or "?")
            out.append(hook_item(cmd, event, h, "", "plugin or project", late.get(cmd, {})))
    return out


def hook_name(command: str) -> str:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    for w in words:
        if PATHISH.fullmatch(w) or w.endswith((".py", ".sh", ".mjs", ".js")):
            return Path(w).name
    return command[:40]


def hook_runs(h: dict[str, Any]) -> tuple[int, int]:
    """(runs, runs that failed: an error, or cut at the time limit)."""
    bad = int(h.get("err", 0)) + int(h.get("cut", 0))
    return int(h.get("ok", 0)) + int(h.get("block", 0)) + bad, bad


def hook_item(
    cmd: str,
    event: str,
    h: dict[str, Any] | None,
    missing: str,
    src: str,
    recent: dict[str, Any] | None = None,
) -> Item:
    """The counts are those of the window (`h`); the flags and the time are those of `recent`
    (left out: `h`). Each event has its own limit, and the worst event against its limit shows."""
    h = h or {}
    late = h if recent is None else recent
    runs, errors = hook_runs(h)
    late_runs, late_bad = hook_runs(late)
    times = [
        (p, SLOW_MS.get(e, SLOW_DEFAULT)) for e, ms in late.get("ms", {}).items() if (p := p90(ms))
    ]
    worst, limit = max(times, key=lambda t: t[0] / t[1], default=(None, SLOW_DEFAULT))
    it = Item(
        kind="hook",
        name=hook_name(cmd),
        where=f"{event}, {src}: {cmd[:120]}",
        runs=runs,
        errors=errors,
        last=float(h["last"]) if h.get("last") else None,
        p90_ms=worst,
        note=f"newest error: {h['error']}" if h.get("error") else "",
    )
    if late.get("cut"):
        it.note = f"{late['cut']} runs cut at the time limit in {RECENT_DAYS} days"
    if missing:
        it.flags.append("missing")
        it.note = f"{missing} does not exist"
    # With few recorded successes the share of the cut runs is not known: most good runs of a
    # silent hook are not in the transcripts. Only the number of cut runs counts then.
    known = late_bad if int(late.get("ok", 0)) >= FAIL_MANY else int(late.get("err", 0))
    if late_bad >= FAIL_MANY or (known >= FAIL_MIN and known / max(1, late_runs) > FAIL_SHARE):
        it.flags.append("failing")
    if worst is not None and worst > limit:
        it.flags.append("slow")
        it.note = it.note or f"p90 {worst} ms, over the {limit} ms limit of its event"
    return it


def skill_items(entries: list[skills.Entry], uses: dict[str, skills.Use]) -> list[Item]:
    """The skills view's rows as kit items: a problem it names, and unused when the item is listed
    and nothing used or names it."""
    out = []
    for e in entries:
        u = uses.get(e.name) or skills.Use()
        it = Item(
            kind=e.kind,
            name=e.name,
            where=str(e.path),
            uses=u.count,
            last=parse_ts(u.last) if u.last else None,
            size=e.body_bytes,
        )
        if e.problems:
            it.flags.append("problem")
            it.note = "; ".join(e.problems)[:100]
        if e.listed and not u.alive:
            it.flags.append("unused")
        out.append(it)
    return out


def plugin_items(
    installed: dict[str, Any],
    settings: dict[str, Any],
    tools: dict[str, Any],
    skill_calls: dict[str, Any],
) -> list[Item]:
    enabled = settings.get("enabledPlugins")
    enabled = enabled if isinstance(enabled, dict) else {}
    plugins = installed.get("plugins")
    out: list[Item] = []
    for full, rows in (plugins if isinstance(plugins, dict) else {}).items():
        name = full.split("@")[0]
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
        path = Path(str(row.get("installPath") or ""))
        on = bool(enabled.get(full, False))
        used = [v for k, v in tools.items() if k.startswith(f"mcp__plugin_{name}_")]
        used += [v for k, v in skill_calls.items() if k.startswith(f"{name}:")]
        uses = sum(int(v[0]) for v in used)
        it = Item(
            kind="plugin",
            name=full,
            where=str(path),
            uses=uses,
            last=max([float(v[1]) for v in used] + [0.0]) or None,
            note="enabled" if on else "installed, not enabled",
        )
        if on and row.get("installPath") and not path.exists():
            it.flags.append("missing")
            it.note = f"enabled, but {path} does not exist"
        elif on and not uses and not name.endswith("-lsp") and not (path / "hooks").exists():
            it.flags.append("unused")
        out.append(it)
    return out


def mcp_items(claude_json: dict[str, Any], tools: dict[str, Any]) -> list[Item]:
    servers = claude_json.get("mcpServers")
    out = []
    for name in sorted(servers if isinstance(servers, dict) else {}):
        rows = [v for k, v in tools.items() if k.startswith(f"mcp__{name}__")]
        it = Item(
            kind="mcp",
            name=name,
            where=".claude.json mcpServers",
            uses=sum(int(v[0]) for v in rows),
            last=max([float(v[1]) for v in rows] + [0.0]) or None,
        )
        if not it.uses:
            it.flags.append("unused")
        out.append(it)
    return out


def rule_items(rules: Path) -> list[Item]:
    out = []
    for p in sorted(rules.glob("*.md")):
        with contextlib.suppress(OSError):
            out.append(
                Item(
                    kind="rule",
                    name=p.stem,
                    where=str(p),
                    size=p.stat().st_size,
                    note="loaded into every session",
                )
            )
    return out


def doc_items(reads: dict[str, Any], docs: Path) -> list[Item]:
    out = []
    for p in sorted(docs.rglob("*.md")):
        row = reads.get(str(p))
        it = Item(
            kind="doc",
            name=str(p.relative_to(docs)),
            where=str(p),
            uses=int(row[0]) if row else 0,
            last=(float(row[1]) or None) if row else None,
        )
        with contextlib.suppress(OSError):
            it.size = p.stat().st_size
        if not it.uses:
            it.flags.append("unused")
        out.append(it)
    return out


def build(
    roots: Roots, now: float, total: dict[str, Any], days: int = WINDOW_DAYS
) -> dict[str, Any]:
    """The kit from the scan's counts and the files of the set-up."""
    settings = load_json(roots.settings)
    entries = skills.inventory(roots)
    uses = skills.usage(roots, entries, days, now)[0]
    items = (
        hook_items(settings, total["hooks"], total["recent"])
        + plugin_items(
            load_json(roots.installed_plugins), settings, total["tools"], total["skills"]
        )
        + mcp_items(load_json(roots.claude_json), total["tools"])
        + skill_items(entries, uses)
        + rule_items(roots.rules)
        + doc_items(total["reads"], roots.docs)
    )
    return {
        "at": now,
        "window_days": days,
        "recent_days": RECENT_DAYS,
        "transcripts": total.get("files", 0),
        "items": [asdict(i) for i in items],
    }


def run(
    roots: Roots, days: int = WINDOW_DAYS, force: bool = False, now: float | None = None
) -> dict[str, Any]:
    """Scan the transcripts (only what was added since the last scan; `force` reads all again) and
    build the kit. Writes only the scan cache in the user cache folder."""
    now = time.time() if now is None else now
    if force:
        with contextlib.suppress(OSError):
            scan_cache_path().unlink()
    return build(roots, now, scan(now, roots.projects, days=days), days)


# ---------------------------------------------------------------- the view

KIND_ORDER = ("hook", "plugin", "mcp", "skill", "command", "agent", "doc", "rule")


def worst(it: dict[str, Any]) -> int:
    flags = it.get("flags") or []
    return min((FLAGS.index(f) for f in flags if f in FLAGS), default=len(FLAGS))


def flagged(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items with a flag, worst first, then the most errors, then by name. Pure."""
    out = [i for i in items if i.get("flags")]
    return sorted(out, key=lambda i: (worst(i), -int(i.get("errors") or 0), i["kind"], i["name"]))


def use_text(it: dict[str, Any], now: float) -> str:
    parts = []
    if it.get("uses") is not None:
        parts.append(f"{it['uses']} uses")
    if it.get("runs") is not None:
        parts.append(f"{it['runs']} runs")
    if it.get("errors"):
        parts.append(f"{it['errors']} errors")
    if it.get("p90_ms") is not None:
        parts.append(f"p90 {it['p90_ms']} ms")
    if it.get("size") is not None and it["kind"] in ("rule", "doc", "skill"):
        parts.append(f"{it['size'] / 1024:.1f} KB")
    if it.get("last"):
        parts.append(f"last {age(it['last'], now)} ago")
    return ", ".join(parts)


def render(kit: dict[str, Any], now: float) -> str:
    """The summary by kind first, then each serious flag with its note, then the unused items in
    one line per kind. Pure."""
    items, days = kit["items"], kit["window_days"]
    bad = flagged(items)
    serious = [i for i in bad if worst(i) < FLAGS.index("unused")]
    quiet = [i for i in bad if worst(i) >= FLAGS.index("unused")]
    lines = [
        f"Kit: {len(items)} items, {len(serious)} to fix, {len(quiet)} unused, "
        f"{kit['transcripts']} transcripts of the last {days} days.",
        "",
        "By kind",
    ]
    for kind in KIND_ORDER:
        rows = [i for i in items if i["kind"] == kind]
        if not rows:
            continue
        n_flag = sum(1 for i in rows if i.get("flags"))
        used = sum(1 for i in rows if (i.get("uses") or i.get("runs")))
        size = sum(int(i.get("size") or 0) for i in rows) if kind == "rule" else 0
        extra = f", {size:,} bytes in every session" if size else ""
        count = "" if kind == "rule" else f", {used} used"
        lines.append(f"  {kind:<8} {len(rows):>3}{count}, {n_flag} flagged{extra}")
        top = sorted(rows, key=lambda i: -(int(i.get("uses") or 0) + int(i.get("runs") or 0)))[:3]
        top = [i for i in top if i.get("uses") or i.get("runs")]
        if top:
            names = ", ".join(
                f"{i['name']} ({int(i.get('uses') or 0) + int(i.get('runs') or 0)})" for i in top
            )
            lines.append(f"           most: {names}")
    lines += ["", "To fix, worst first"]
    if not serious:
        lines.append("  nothing fails, is missing or is slow")
    for it in serious:
        lines.append(
            f"  {' '.join(it['flags']):<16} {it['kind']} {it['name']}: {use_text(it, now)}"
        )
        if it.get("note"):
            lines.append(f"      {it['note']}")
    if quiet:
        lines += ["", f"Unused in {days} days (a hint, not a verdict)"]
        for kind in KIND_ORDER:
            names = [i["name"] for i in quiet if i["kind"] == kind]
            if names:
                lines.append(f"  {kind:<8} {len(names):>3}: {', '.join(names)}")
    return "\n".join(lines)

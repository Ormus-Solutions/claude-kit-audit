"""The skills view: what each skill, command and agent costs, and whether it earns it.

Two costs, measured from the files:

- per session: the name and description of every listed skill, command and agent go into every new
  session's prompt (a skill with `disable-model-invocation: true` is not listed, so it costs nothing
  until it is typed);
- per use: the whole SKILL.md (or command file) loads each time it runs.

Use comes from three places: the transcripts under <config>/projects (Skill tool calls, typed
/commands, a Read of the item's file, Agent calls), `skillUsage` in .claude.json (a count and a
last-use time per skill, kept past the transcripts' clean-up), and references from
<config>/scripts, CLAUDE.md, the rules and the skills in use (a skill that a script calls once a
month is not dead).

Nothing here changes a file. Token figures are bytes // BYTES_PER_TOKEN: an estimate, and marked so.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from claude_kit_audit.paths import Roots, load_json

Kind = Literal["skill", "command", "agent"]
BYTES_PER_TOKEN = 4  # a rough English average: every token figure here is an estimate
HEAVY_BODY = 5_000  # bytes: a SKILL.md over this has detail that could sit in references/
LONG_DESC = 500  # characters: a description longer than this costs every session
SPEC_DESC = 1024  # characters: the Agent Skills spec's maximum description length
SIMILAR = 0.4  # word overlap (Jaccard) from which two descriptions are worth a look side by side
RELATED = 0.25  # a candidate this close to an installed item gets "read the two side by side"
STOP = set(
    "about after also always another before being between both cannot could does doing done each "
    "even every from have here into just like make many more most much must need never only other "
    "over same should some such than that their them then there these they this those through "
    "under until upon used uses using very want wants what when where which while will with within "
    "without would your user users skill skills claude code command commands agent agents task "
    "tasks triggers trigger includes include based".split()
)


@dataclass
class Entry:
    kind: Kind
    name: str  # as it is invoked: "plan", "dev:api", "some-plugin:lint"
    path: Path  # the SKILL.md or the .md file
    source: str  # "local" or the plugin id
    description: str
    listed: bool  # its name and description go into every session
    body_bytes: int
    problems: list[str] = field(default_factory=list)

    @property
    def listing_bytes(self) -> int:
        """What the entry adds to every session's prompt: one line "- name: description"."""
        return len(f"- {self.name}: {self.description}\n".encode()) if self.listed else 0

    @property
    def local(self) -> bool:
        return self.source == "local"


@dataclass
class Use:
    count: int = 0  # uses in the window, from the transcripts
    last: str = ""  # the newest use seen anywhere, ISO time
    counter: int = 0  # the skillUsage count (all time)
    refs: list[str] = field(default_factory=list)  # where a script, rule or used skill names it

    @property
    def alive(self) -> bool:
        return self.count > 0 or bool(self.refs)


@dataclass
class Finding:
    kind: str
    name: str
    detail: str
    bytes_saved: int = 0  # per session for listing findings, per window for body findings


# ---------- reading the files ----------

BLOCK = {">", ">-", ">+", "|", "|-", "|+"}


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    """The `key: value` pairs of a Markdown file's YAML front matter and the body after it.
    Handles plain, quoted and block (> |) values, which is all a SKILL.md uses; nested keys are
    skipped. Pure."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text
    meta: dict[str, str] = {}
    i = 1
    while i < end:
        m = re.match(r"([A-Za-z0-9_-]+):\s*(.*)$", lines[i])
        i += 1
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if val in BLOCK or val == "":
            block: list[str] = []
            while i < end and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            if val.startswith("|"):
                val = "\n".join(block).strip()
            else:
                val = " ".join(b for b in block if b)
        elif len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1].replace('\\"', '"') if val[0] == '"' else val[1:-1].replace("''", "'")
        meta[key] = val
    return meta, "\n".join(lines[end + 1 :])


def is_true(v: str | None) -> bool:
    return str(v or "").strip().lower() in ("true", "yes", "1")


def read_entry(kind: Kind, name: str, path: Path, source: str) -> Entry:
    try:
        text = path.read_text(errors="replace")
    except OSError as err:
        return Entry(kind, name, path, source, "", False, 0, [f"unreadable: {err.strerror}"])
    meta = frontmatter(text)[0]
    desc = " ".join(meta.get("description", "").split())
    listed = not is_true(meta.get("disable-model-invocation"))
    e = Entry(kind, name, path, source, desc, listed, len(text.encode()))
    if not meta:
        e.problems.append("no front matter")
    if listed and not desc:
        e.problems.append("no description: listed, but the model cannot tell when to use it")
    if kind == "agent" and not (meta.get("name") and desc):
        e.listed = False  # see the README's limits: measured on one Claude Code version
        e.problems = ["not loaded: an agent needs name and description in its front matter"]
    return e


def hidden(parts: Iterable[str]) -> bool:
    return any(part.startswith(("_", ".")) for part in parts)


def skill_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not hidden([p.name]))


def command_files(root: Path) -> list[tuple[str, Path]]:
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root)
        if hidden(rel.parts) or p.name == "README.md":
            continue
        out.append((":".join(rel.with_suffix("").parts), p))
    return out


def scan_tree(root: Path, source: str, prefix: str = "") -> list[Entry]:
    """Skills, commands and agents under one root (the config folder, or a plugin's folder)."""
    out: list[Entry] = []
    for d in skill_dirs(root / "skills"):
        md = d / "SKILL.md"
        if md.exists():
            out.append(read_entry("skill", prefix + d.name, md, source))
        else:
            out.append(
                Entry(
                    "skill", prefix + d.name, d, source, "", False, 0, ["folder without SKILL.md"]
                )
            )
    for name, p in command_files(root / "commands"):
        out.append(read_entry("command", prefix + name, p, source))
    agents = root / "agents"
    if agents.is_dir():
        for p in sorted(agents.rglob("*.md")):
            if p.name == "README.md" or hidden(p.relative_to(agents).parts) or not p.is_file():
                continue
            try:
                own = frontmatter(p.read_text(errors="replace"))[0].get("name")
            except OSError:
                own = None  # read_entry reports the file as unreadable, under its file name
            out.append(read_entry("agent", prefix + (own or p.stem), p, source))
    return out


def enabled_plugins(roots: Roots) -> list[tuple[str, Path]]:
    """(plugin id, install folder) of every enabled plugin, from settings.json and
    installed_plugins.json."""
    enabled = {k for k, v in (load_json(roots.settings).get("enabledPlugins") or {}).items() if v}
    installed = load_json(roots.installed_plugins).get("plugins") or {}
    out = []
    for pid, installs in sorted(installed.items()):
        if pid not in enabled or not isinstance(installs, list) or not installs:
            continue
        last = installs[-1] if isinstance(installs[-1], dict) else {}
        path = Path(str(last.get("installPath") or ""))
        if last.get("installPath") and path.is_dir():
            out.append((pid, path))
    return out


def mark_copies(entries: list[Entry]) -> None:
    """Byte-identical files of one kind are listed once (see the README's limits). The later name
    is marked as not listed."""
    first: dict[tuple[str, bytes], Entry] = {}
    for e in sorted(entries, key=lambda x: x.name):
        try:
            body = e.path.read_bytes() if e.path.is_file() else b""
        except OSError:
            continue
        if not body or not e.listed:
            continue
        key = (e.kind, hashlib.sha256(body).digest())
        if key in first:
            e.listed = False
            other = first[key]
            linked = e.path.is_symlink() or other.path.is_symlink()
            what = (
                f"same file as {other.name} (a symlink)"
                if linked
                else f"identical copy of {other.name}"
            )
            e.problems.append(f"{what}: only one is listed")
        else:
            first[key] = e


def inventory(roots: Roots) -> list[Entry]:
    entries = scan_tree(roots.claude, "local")
    for pid, path in enabled_plugins(roots):
        entries += scan_tree(path, pid, pid.split("@")[0] + ":")
    mark_copies(entries)
    return entries


def added_dates(roots: Roots, entries: list[Entry]) -> dict[str, str]:
    """When each entry arrived: a plugin's install time, else the file's modification time. ISO
    dates."""
    installed = load_json(roots.installed_plugins).get("plugins") or {}
    plugin_day = {
        pid.split("@")[0]: str(
            (v[-1] if isinstance(v, list) and v else {}).get("installedAt") or ""
        )[:10]
        for pid, v in installed.items()
    }
    out: dict[str, str] = {}
    for e in entries:
        if not e.local:
            out[e.name] = plugin_day.get(e.source.split("@")[0], "")
        if not out.get(e.name):
            try:
                out[e.name] = dt.date.fromtimestamp(e.path.stat().st_mtime).isoformat()
            except OSError:
                out[e.name] = ""
    return out


# ---------- use ----------

USE_MARKS = (b'"name":"Skill"', b"<command-name>/", b'"subagent_type"')
FILE_MARKS = (b"SKILL.md", b"/commands/", b"/agents/")


def transcript_files(projects: Path) -> list[Path]:
    return sorted(projects.glob("*/**/*.jsonl")) if projects.is_dir() else []


def transcript_lines(files: Iterable[Path]) -> Iterator[str]:
    """The transcript records that can hold a use: a Skill or Agent call, a typed /command, or a
    file tool on a skill's, command's or agent's file. Every other record is skipped unread."""
    for p in files:
        try:
            with p.open("rb") as f:
                for line in f:
                    if any(m in line for m in USE_MARKS) or (
                        b'"file_path"' in line and any(m in line for m in FILE_MARKS)
                    ):
                        yield line.decode(errors="replace")
        except OSError:
            continue


CMD_RE = re.compile(r"<command-name>/([^<\s]+)</command-name>")
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def uses_in(lines: Iterable[str], by_path: dict[str, str]) -> list[tuple[str, str]]:
    """(name, ISO time) of every use in transcript records, each tool call or typed command once.
    `by_path` maps a skill's, command's or agent's file to its name, for Read calls. A Read in a
    session that also edits the file is maintenance, not use, and does not count. Only names and
    times leave this function. Pure."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    reads: list[tuple[str, str, str, str]] = []  # session, file, name, time
    edited: set[tuple[str, str]] = set()
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        ts = str(rec.get("timestamp") or "")
        session = str(rec.get("sessionId") or "")
        message = rec.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                tid = str(b.get("id") or "")
                if tid and tid in seen:
                    continue
                raw = b.get("input")
                inp: dict[str, Any] = raw if isinstance(raw, dict) else {}
                tool = b.get("name")
                name: str | None = None
                if tool == "Skill":
                    name = str(inp.get("skill") or "").lstrip("/")
                elif tool in ("Agent", "Task"):
                    name = str(inp.get("subagent_type") or "")
                elif tool == "Read" or tool in EDITS:
                    fp = os.path.normpath(os.path.expanduser(str(inp.get("file_path") or "")))
                    if fp in by_path:
                        seen.add(tid)
                        if tool == "Read":
                            reads.append((session, fp, by_path[fp], ts))
                        else:
                            edited.add((session, fp))
                    continue
                if name:
                    seen.add(tid)
                    out.append((name, ts))
        if rec.get("type") == "user":
            text = content if isinstance(content, str) else ""
            if isinstance(content, list):
                text = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
            for cmd in CMD_RE.findall(text):
                key = f"{rec.get('uuid') or hashlib.sha256(line.encode()).hexdigest()}/{cmd}"
                if key not in seen:
                    seen.add(key)
                    out.append((cmd, ts))
    out += [(name, ts) for session, fp, name, ts in reads if (session, fp) not in edited]
    return out


def iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S")


def ms_iso(ms: Any) -> str:
    try:
        return iso(float(ms) / 1000) + ".000Z"
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def ref_pattern(name: str) -> re.Pattern[str]:
    n = re.escape(name)
    return re.compile(
        rf"(?<![\w./-])/{n}(?![\w:-])|(?<![\w-])skills/{n}/|(?<![\w-])commands/{n}\.md"
    )


def ref_texts(roots: Roots, entries: list[Entry], alive: set[str]) -> list[tuple[str, str]]:
    """(label, text) of every place that can keep a skill alive without a session typing it: the
    config folder's scripts, CLAUDE.md and rules, and the bodies of the skills in use."""
    out: list[tuple[str, str]] = []
    for pat in ("scripts/*", "CLAUDE.md", "rules/*.md"):
        for p in sorted(roots.claude.glob(pat)):
            try:
                if p.is_file() and p.stat().st_size < 2_000_000:
                    out.append((str(p.relative_to(roots.claude)), p.read_text(errors="replace")))
            except OSError:
                pass
    for e in entries:
        if e.name in alive and e.path.is_file():
            out.append((f"{e.kind} {e.name}", e.path.read_text(errors="replace")))
    return out


def usage(
    roots: Roots,
    entries: list[Entry],
    days: int,
    now: float | None = None,
    lines: Iterable[str] | None = None,
) -> tuple[dict[str, Use], dict[str, Any]]:
    """Each entry's use in the last `days`, and the facts about the reading."""
    cutoff = iso((time.time() if now is None else now) - days * 86400)
    by_path = {os.path.normpath(str(e.path)): e.name for e in entries}
    uses = {e.name: Use() for e in entries}
    files = transcript_files(roots.projects) if lines is None else []
    span = ""
    for name, ts in uses_in(transcript_lines(files) if lines is None else lines, by_path):
        span = min(span, ts) if span and ts else span or ts
        u = uses.get(name)
        if u is None:
            continue
        if ts >= cutoff:
            u.count += 1
        u.last = max(u.last, ts)
    counters = load_json(roots.claude_json).get("skillUsage")
    counters = counters if isinstance(counters, dict) else {}
    for name, c in counters.items():
        u = uses.get(name)
        if u is None or not isinstance(c, dict):
            continue
        u.counter += int(c.get("usageCount") or 0)
        last = ms_iso(c.get("lastUsedAt")) if c.get("lastUsedAt") else ""
        u.last = max(u.last, last)
        if last >= cutoff and u.count == 0:
            u.count = 1  # used in the window, but its transcript is gone: at least once
    alive = {n for n, u in uses.items() if u.count}
    texts = ref_texts(roots, entries, alive)
    for e in entries:
        pat = ref_pattern(e.name)
        uses[e.name].refs = [
            label for label, text in texts if label.split(" ", 1)[-1] != e.name and pat.search(text)
        ][:5]
    facts = {
        "window_days": days,
        "transcripts": len(files),
        "oldest_use_seen": span,
        "counters": len(counters),
    }
    return uses, facts


# ---------- findings ----------


def words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z][a-z0-9]{3,}", text.lower()):
        w = re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 5 else w
        if w not in STOP:
            out.add(w)
    return out


def entry_words(name: str, description: str) -> set[str]:
    return words(name.replace("-", " ") + " " + description)


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def similar_pairs(
    entries: list[Entry], threshold: float = SIMILAR
) -> list[tuple[float, Entry, Entry]]:
    """Pairs of listed entries whose descriptions share most of their words: candidates for one
    to go. Pure."""
    sets = [(e, entry_words(e.name, e.description)) for e in entries if e.listed and e.description]
    out = []
    for i, (a, wa) in enumerate(sets):
        for b, wb in sets[i + 1 :]:
            if a.kind != b.kind and "agent" in (a.kind, b.kind):
                continue
            s = jaccard(wa, wb)
            if s >= threshold:
                out.append((round(s, 2), a, b))
    return sorted(out, key=lambda t: -t[0])


ORDER = ["broken", "unused", "heavy", "long", "clash", "similar", "new", "dormant"]


def findings(
    entries: list[Entry], uses: dict[str, Use], added: dict[str, str] | None = None, since: str = ""
) -> list[Finding]:
    """What to remove, slim, trim, merge or fix, the biggest saving first within each kind. An
    unused item that arrived on or after `since` (the window's first day) is "new", not yet a
    candidate to remove. Pure."""
    out: list[Finding] = []
    added = added or {}
    for e in entries:
        u = uses.get(e.name) or Use()
        last = f"last use {u.last[:10]}" if u.last else "no use on record"
        if e.listed and not u.alive and since and added.get(e.name, "") >= since:
            out.append(
                Finding(
                    "new", e.name, f"{e.kind}, added {added[e.name]}: judge it after a full window"
                )
            )
        elif e.listed and not u.alive:
            out.append(Finding("unused", e.name, f"{e.kind}, {last}", e.listing_bytes))
        elif not e.listed and not u.alive and e.local and e.kind != "agent" and e.body_bytes:
            if not e.problems:
                out.append(
                    Finding("dormant", e.name, f"not listed (costs nothing per session), {last}")
                )
        if e.body_bytes > HEAVY_BODY and u.count:
            extra = (e.body_bytes - HEAVY_BODY) * u.count
            out.append(
                Finding("heavy", e.name, f"{e.body_bytes:,} bytes per use, {u.count} uses", extra)
            )
        if e.listed and len(e.description) > LONG_DESC:
            over = f" (over the {SPEC_DESC} spec limit)" if len(e.description) > SPEC_DESC else ""
            out.append(
                Finding(
                    "long", e.name, f"{len(e.description)} chars{over}", len(e.description) - 300
                )
            )
        for p in e.problems:
            out.append(Finding("broken", e.name, p))
    seen: dict[str, Entry] = {}
    for e in entries:
        short = e.name.split(":")[-1]
        other = seen.get(short)
        if other and other.kind != "agent" and e.kind != "agent":
            detail = (
                f"{other.kind} {other.name} ({other.source}) and {e.kind} {e.name} ({e.source})"
            )
            out.append(Finding("clash", short, detail))
        seen.setdefault(short, e)
    for s, a, b in similar_pairs(entries):
        ua, ub = uses.get(a.name) or Use(), uses.get(b.name) or Use()
        out.append(
            Finding(
                "similar",
                f"{a.name} ~ {b.name}",
                f"{s:.2f} word overlap; uses {ua.count} / {ub.count}",
            )
        )
    return sorted(out, key=lambda f: (ORDER.index(f.kind), -f.bytes_saved, f.name))


# ---------- the report ----------


def est(n: int) -> int:
    return n // BYTES_PER_TOKEN


def tokens(n: int) -> str:
    return f"{n:,} bytes, about {est(n):,} tokens (estimate)"


def audit(roots: Roots, days: int = 30, now: float | None = None) -> dict[str, Any]:
    """The whole skills view as one JSON-ready document. Reads; writes nothing."""
    now = time.time() if now is None else now
    entries = inventory(roots)
    uses, facts = usage(roots, entries, days, now)
    since = dt.date.fromtimestamp(now - days * 86400).isoformat()
    found = findings(entries, uses, added_dates(roots, entries), since)
    listed = [e for e in entries if e.listed]
    by_kind = {}
    for kind in ("skill", "command", "agent"):
        ks = [e for e in listed if e.kind == kind]
        size = sum(e.listing_bytes for e in ks)
        by_kind[kind] = {
            "listed": len(ks),
            "local": sum(1 for e in ks if e.local),
            "listing_bytes": size,
            "listing_tokens_estimate": est(size),
        }
    total = sum(e.listing_bytes for e in listed)
    env = load_json(roots.settings).get("env")
    return {
        "date": dt.date.fromtimestamp(now).isoformat(),
        "bytes_per_token": BYTES_PER_TOKEN,
        "facts": facts,
        "totals": {
            "items": len(entries),
            "listed": len(listed),
            "listing_bytes": total,
            "listing_tokens_estimate": est(total),
            "by_kind": by_kind,
            "char_budget": (env if isinstance(env, dict) else {}).get(
                "SLASH_COMMAND_TOOL_CHAR_BUDGET"
            ),
        },
        "entries": [
            {
                **{k: v for k, v in asdict(e).items() if k != "path"},
                "path": str(e.path),
                "listing_bytes": e.listing_bytes,
                "listing_tokens_estimate": est(e.listing_bytes),
                "body_tokens_estimate": est(e.body_bytes),
                "use": asdict(uses[e.name]),
            }
            for e in entries
        ],
        "overlaps": [
            {"a": a.name, "b": b.name, "word_overlap": s} for s, a, b in similar_pairs(entries)
        ],
        "findings": [asdict(f) for f in found],
    }


HEADS = {
    "broken": "Broken: fix or remove",
    "unused": "Unused and listed: candidates to remove (saving per session)",
    "heavy": f"Heavy and used: move detail to references/ (bytes over {HEAVY_BODY:,} x uses)",
    "long": f"Long descriptions, over {LONG_DESC} characters: trim (saving per session)",
    "clash": "Same name in two places: one shadows the other",
    "similar": "Similar descriptions: check for a duplicate",
    "new": "New, unused so far: not judged until a full window passed",
    "dormant": "Dormant, not listed: no cost per session, remove only to tidy",
}


def report(doc: dict[str, Any], top: int | None = 20) -> str:
    """The text view of `audit`'s document: the totals, a table of the items (the `top` costliest
    per session; None shows all), then the findings by kind. Pure."""
    t, facts = doc["totals"], doc["facts"]
    lines = [
        f"Skills audit {doc['date']}: {t['items']} items, {t['listed']} listed in every session."
    ]
    for kind, k in t["by_kind"].items():
        lines.append(
            f"  {kind + 's':<9} {k['listed']:>3} listed ({k['local']} local, "
            f"{k['listed'] - k['local']} from plugins): {tokens(k['listing_bytes'])}"
        )
    budget = f"; SLASH_COMMAND_TOOL_CHAR_BUDGET {t['char_budget']}" if t.get("char_budget") else ""
    lines.append(f"  per session: {tokens(t['listing_bytes'])}{budget}")
    lines.append(
        f"Use: last {facts['window_days']} days, {facts['transcripts']} transcripts, oldest use "
        f"seen {facts['oldest_use_seen'][:10] or 'none'}, {facts['counters']} skillUsage counters."
    )
    rows = sorted(doc["entries"], key=lambda e: (-e["listing_bytes"], -e["body_bytes"], e["name"]))
    shown = rows if top is None else rows[:top]
    lines += ["", f"{'NAME':<32} {'KIND':<8} {'SESSION B':>9} {'USE B':>8} {'USES':>5}  LAST USE"]
    for e in shown:
        u = e["use"]
        lines.append(
            f"{e['name'][:32]:<32} {e['kind']:<8} {e['listing_bytes']:>9,} {e['body_bytes']:>8,} "
            f"{u['count']:>5}  {u['last'][:10] or '-'}"
        )
    if len(shown) < len(rows):
        lines.append(f"... {len(rows) - len(shown)} more (--all, or --json)")
    lines.append("SESSION B: bytes added to every session. USE B: bytes loaded on each use.")
    by: dict[str, list[dict[str, Any]]] = {}
    for f in doc["findings"]:
        by.setdefault(f["kind"], []).append(f)
    for kind, head in HEADS.items():
        fs = by.get(kind) or []
        if not fs:
            continue
        saved = sum(f["bytes_saved"] for f in fs)
        lines.append(f"\n{head}: {len(fs)}" + (f", {tokens(saved)}" if saved else ""))
        for f in fs[:12]:
            size = f"  [{f['bytes_saved']:,} B]" if f["bytes_saved"] else ""
            lines.append(f"  {f['name']:<34} {f['detail']}{size}")
        if len(fs) > 12:
            lines.append(f"  ... {len(fs) - 12} more (--json)")
    return "\n".join(lines)


# ---------- a candidate, before it is installed ----------


def overlap(path: Path, roots: Roots, days: int = 30, top: int = 5) -> dict[str, Any]:
    """How a candidate skill (its folder or its SKILL.md) compares with what is installed: a name
    clash, what it would add per session and per use, and the closest installed items."""
    md = path / "SKILL.md" if path.is_dir() else path
    if path.is_dir() and not md.exists():  # a pack: the skills sit in subfolders
        found = sorted(path.rglob("SKILL.md"))
        if len(found) != 1:
            rel = [str(f.parent.relative_to(path)) for f in found[:20]]
            return {"error": f"{path}: {len(found)} skills inside; name one folder", "inside": rel}
        md = found[0]
    if not md.is_file():
        return {"error": f"{md}: no such SKILL.md", "inside": []}
    cand = read_entry("skill", md.parent.name, md, "candidate")
    name = frontmatter(md.read_text(errors="replace"))[0].get("name") or cand.name
    cand.name = name
    entries = inventory(roots)
    uses = usage(roots, entries, days)[0]
    cw = entry_words(name, cand.description)
    scored = [
        (jaccard(cw, entry_words(e.name, e.description)), e)
        for e in entries
        if e.listed and e.description and e.kind != "agent"
    ]
    scored.sort(key=lambda t: -t[0])
    clash = [e for e in entries if e.name.split(":")[-1] == name]
    if clash:
        verdict = "the name is taken; rename it before an install."
    elif scored and scored[0][0] >= SIMILAR:
        verdict = f"overlaps {scored[0][1].name}; install it only if it is clearly better."
    elif scored and scored[0][0] >= RELATED:
        verdict = f"related to {scored[0][1].name}; read the two side by side before an install."
    else:
        verdict = "no close overlap measured."
    return {
        "name": name,
        "listed": cand.listed,
        "listing_bytes": cand.listing_bytes,
        "listing_tokens_estimate": est(cand.listing_bytes),
        "body_bytes": cand.body_bytes,
        "body_tokens_estimate": est(cand.body_bytes),
        "problems": cand.problems,
        "window_days": days,
        "clashes": [
            {"kind": e.kind, "name": e.name, "source": e.source, "path": str(e.path)} for e in clash
        ],
        "closest": [
            {
                "name": e.name,
                "kind": e.kind,
                "word_overlap": round(s, 2),
                "uses": uses[e.name].count,
            }
            for s, e in scored[:top]
        ],
        "verdict": verdict,
    }


def overlap_text(d: dict[str, Any]) -> str:
    if "error" in d:
        return "\n".join([d["error"], *(f"  {r}" for r in d["inside"])])
    lines = [
        f"Candidate {d['name']}: {tokens(d['listing_bytes'])} per session"
        + ("" if d["listed"] else " (not listed: disable-model-invocation)")
        + f", {tokens(d['body_bytes'])} per use."
    ]
    lines += [f"  problem: {p}" for p in d["problems"]]
    for c in d["clashes"]:
        lines.append(f"  NAME CLASH: {c['kind']} {c['name']} ({c['source']}) at {c['path']}")
    lines.append(f"  closest installed (word overlap; uses in the last {d['window_days']} days):")
    for c in d["closest"]:
        lines.append(f"    {c['word_overlap']:.2f}  {c['name']:<30} {c['kind']}, {c['uses']} uses")
    lines.append(f"  verdict: {d['verdict']}")
    return "\n".join(lines)

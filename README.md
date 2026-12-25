<h1 align="center">claude-kit-audit</h1>

<p align="center">
  <em>What in your Claude Code set-up costs context, is unused, fails or is slow</em>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-aa8142?style=flat-square" alt="License: MIT" />
  <img src="https://img.shields.io/badge/python-3.11%2B-aa8142?style=flat-square" alt="Python 3.11 or newer" />
  <img src="https://img.shields.io/badge/dependencies-none-aa8142?style=flat-square" alt="No dependencies" />
</p>

---

One command, two views of the folder Claude Code keeps its set-up in:

- `claude-kit-audit skills`: what each skill, command and agent adds to every session, what it
  loads on each use, how often it was used, which descriptions are too long, and which pairs of
  descriptions overlap.
- `claude-kit-audit kit`: hooks, plugins, MCP servers, skills, rules and docs in one list, each
  with its use, its errors and its speed in the last 30 days, and a flag when it is missing,
  failing, slow, has a problem or is unused.

It is for anyone whose Claude Code set-up has grown: many skills, commands, agents, hooks, plugins
or MCP servers, and no list of which ones are used.

It reads. It never changes your set-up. Python standard library only.

## Install

```bash
git clone https://github.com/Ormus-Solutions/claude-kit-audit
pip install ./claude-kit-audit
```

If `pip` is not on your system, or you want the tool apart from the system's Python, install it
in a virtual environment:

```bash
python3 -m venv kit-audit-venv
. kit-audit-venv/bin/activate
pip install ./claude-kit-audit
claude-kit-audit --version
```

```
0.1.0
```

The install fetches the build tool `hatchling` from PyPI. The tool itself has no dependencies.

Or run it from the clone with nothing installed:

```bash
cd claude-kit-audit
PYTHONPATH=src python3 -m claude_kit_audit kit
```

Needs Python 3.11 or newer.

## Example

Every line below comes from the invented home that `tests/demo_home.py` writes: three skills, one
command, one agent, two hooks, one MCP server, one rule, two docs and two transcripts, and beside
it one candidate skill that is not installed. You can make the same home and get the same output;
only the date and the "ago" times follow your clock. If `CLAUDE_CONFIG_DIR` is set in your shell,
unset it for these commands: it names the folder to read and wins over `HOME`. The first command
prints the config folder it wrote. It writes over `.claude/settings.json` and `.claude.json` of
the folder you name, so it refuses a folder whose `.claude` or `.claude.json` it did not make.

```bash
python3 tests/demo_home.py /tmp/demo-home
HOME=/tmp/demo-home claude-kit-audit kit
```

```
/tmp/demo-home/.claude
Kit: 11 items, 2 to fix, 2 unused, 2 transcripts of the last 30 days.

By kind
  hook       2, 2 used, 2 flagged
           most: format-check.sh (10), lint-guard.py (8)
  mcp        1, 1 used, 0 flagged
           most: tracker (2)
  skill      3, 1 used, 1 flagged
           most: release-notes (2)
  command    1, 1 used, 0 flagged
           most: standup (1)
  agent      1, 1 used, 0 flagged
           most: schema-reviewer (1)
  doc        2, 1 used, 1 flagged
           most: release-guide.md (1)
  rule       1, 0 flagged, 37 bytes in every session

To fix, worst first
  failing          hook format-check.sh: 10 runs, 4 errors, p90 35 ms, last 57m ago
      newest error: exit 2
  slow             hook lint-guard.py: 8 runs, p90 900 ms, last 59m ago
      p90 900 ms, over the 500 ms limit of its event

Unused in 30 days (a hint, not a verdict)
  skill      1: changelog-draft
  doc        1: oncall-notes.md
```

```bash
HOME=/tmp/demo-home claude-kit-audit skills
```

```
Skills audit 2026-12-25: 5 items, 4 listed in every session.
  skills      2 listed (2 local, 0 from plugins): 192 bytes, about 48 tokens (estimate)
  commands    1 listed (1 local, 0 from plugins): 69 bytes, about 17 tokens (estimate)
  agents      1 listed (1 local, 0 from plugins): 94 bytes, about 23 tokens (estimate)
  per session: 355 bytes, about 88 tokens (estimate)
Use: last 30 days, 2 transcripts, oldest use seen 2026-12-25, 0 skillUsage counters.

NAME                             KIND     SESSION B    USE B  USES  LAST USE
changelog-draft                  skill          103      173     0  -
schema-reviewer                  agent           94      137     1  2026-12-25
release-notes                    skill           89      155     2  2026-12-25
standup                          command         69       83     1  2026-12-25
deploy-checklist                 skill            0      186     0  -
SESSION B: bytes added to every session. USE B: bytes loaded on each use.

Unused and listed: candidates to remove (saving per session): 1, 103 bytes, about 25 tokens (estimate)
  changelog-draft                    skill, no use on record  [103 B]

Similar descriptions: check for a duplicate: 1
  changelog-draft ~ release-notes    0.89 word overlap; uses 0 / 2

Dormant, not listed: no cost per session, remove only to tidy: 1
  deploy-checklist                   not listed (costs nothing per session), no use on record
```

Before you install a skill, compare it with what you have:

```bash
HOME=/tmp/demo-home claude-kit-audit skills overlap /tmp/demo-home/candidates/notes-writer
```

```
Candidate notes-writer: 88 bytes, about 22 tokens (estimate) per session, 152 bytes, about 38 tokens (estimate) per use.
  closest installed (word overlap; uses in the last 30 days):
    0.70  release-notes                  skill, 2 uses
    0.64  changelog-draft                skill, 0 uses
    0.07  standup                        command, 1 uses
  verdict: overlaps release-notes; install it only if it is clearly better.
```

The verdict is `overlaps` from a word overlap of 0.4 with the closest installed skill or command,
`related` from 0.25, and `no close overlap measured` below that. A name that is already taken is
reported first. The command exits 1 when the folder holds no `SKILL.md`, or more than one.

## Options

| Option | Views | What it does |
|---|---|---|
| `--json` | both, and `overlap` | The same data as JSON |
| `--days N` | both | The window of use in days (default 30) |
| `--config-dir DIR` | both | The config folder to read (default `$CLAUDE_CONFIG_DIR`, else `~/.claude`) |
| `--all` | `skills` | List every item, not only the 20 that cost most per session |
| `--force` | `kit` | Drop the scan cache and read every transcript again |

## How it works

**Cost.** The name and description of every listed skill, command and agent go into each new
session. The audit counts one line `- name: description` per listed item, in bytes. A skill with
`disable-model-invocation: true` is not listed, so it counts 0 until you type it. The cost of a
use is the size of the whole `SKILL.md` or command file. Token figures are bytes divided by 4:
an estimate, and every figure says so.

**Use.** A skill counts as used when a transcript holds a Skill call with its name, a typed
`/command`, an Agent call with its name, or a Read of its file in a session that did not also
edit that file. The `skillUsage` counters in `.claude.json` add uses whose transcript is gone.
An item that a script in `<config>/scripts`, `CLAUDE.md`, a rule or a skill in use names is kept
alive: it is not reported as unused.

**Findings of the skills view.**

| Finding | Rule |
|---|---|
| broken | no front matter, no description, a skill folder without `SKILL.md`, an agent without name and description, an identical copy, a file that cannot be read |
| unused | listed, no use in the window, named nowhere |
| heavy | body over 5,000 bytes, and used |
| long | description over 500 characters; over 1,024 it also breaks the Agent Skills spec limit |
| clash | the same short name in two places |
| similar | two descriptions share 0.4 or more of their words (Jaccard, filler words left out) |
| new | unused, but added inside the window: not judged yet |
| dormant | not listed and not used: no cost per session |

**Flags of the kit view**, worst first.

| Flag | Rule |
|---|---|
| missing | a hook command names a script that does not exist, or an enabled plugin's folder is gone |
| failing | in the last 7 days a hook had 20 or more failed runs, or 3 or more that are over 5% of its runs. A run cut at its time limit counts as failed; for the 5% rule it counts only when 20 or more good runs are on record |
| slow | a hook's 90th percentile in the last 7 days is over the limit of its event: 500 ms for PreToolUse and PostToolUse, 1000 ms for UserPromptSubmit, 3000 ms for the rest |
| problem | the skills view reports the item as broken |
| unused | no use in the window: an enabled plugin (not one that ships hooks, or whose name ends in `-lsp`), an MCP server, a listed skill, command or agent, a doc |

**The scan.** The kit view reads the transcripts changed in the window, in whole lines, and keeps
per file the offset it reached. The next run reads only what was added. A file that shrank, or
that grew and whose first 1,024 bytes changed, is read again from the start. The use of skills,
commands and agents is counted on every run from all transcripts, but only the records that can
hold a use are parsed.

## What it reads, and what it keeps

| Source | What is taken |
|---|---|
| `<config>/skills`, `commands`, `agents`, and the same folders of enabled plugins | names, descriptions, sizes |
| `<config>/settings.json` | hook commands, `enabledPlugins`, one `env` value (`SLASH_COMMAND_TOOL_CHAR_BUDGET`) |
| `<config>/plugins/installed_plugins.json` | plugin ids, install folders, install dates |
| `.claude.json` (in the home folder, or inside the config folder when you name one and the file is there) | the names of user-scope `mcpServers`, and `skillUsage` |
| `<config>/rules/*.md`, `<config>/docs/**/*.md` | names and sizes |
| `<config>/scripts/*`, `<config>/CLAUDE.md`, rules | searched for the names of skills and commands |
| `<config>/projects/*/**/*.jsonl` (the transcripts) | tool names, Skill and Agent targets, typed `/command` names, paths of Markdown files under a `docs/` folder, whether a file tool touched a skill's, command's or agent's own file, and for each hook run its command, event, exit code and time |

It prints counts, names, sizes and times, and with `skills --json` the description of every
skill, command and agent. It never prints or stores a line of transcript text:
not a message, not a tool result, not a hook's output. The tests put a marker word in every
message and hook output of the invented transcripts and fail if it shows up in any output or in
the cache.

The one file it writes is `scan.json` in `$XDG_CACHE_HOME/claude-kit-audit` (else
`~/.cache/claude-kit-audit`). It holds the transcript paths, their offsets and the counts above.
It keeps each hook command in full, as the transcript recorded it: the cut to 120 characters is
for the output only. Delete it at any time. The `skills` view writes nothing.

## Limits

- **Unused is a hint, not a verdict.** A hook that prints nothing can go unrecorded in the
  transcripts, so a hook with 0 runs gets no flag at all, and a plugin that ships hooks is never
  called unused. For the other kinds, an item used only on another machine looks unused here.
- **Tokens are an estimate**: bytes divided by 4. The listing line `- name: description` is a
  model of what a session loads, not a copy of Claude Code's prompt.
- **Only what the transcripts still hold.** A use in a transcript that was cleaned up is counted
  only through `skillUsage`.
- **The transcript format is not a public contract.** The scan matches the compact JSON that
  Claude Code writes. If the format changes, counts drop until the patterns are updated.
- **User scope only.** MCP servers of a project (`.mcp.json`) and hooks of a project or a plugin
  are not listed from their files. Such a hook shows up when a transcript recorded a run of it.
- **Two rules come from measurements on one Claude Code version** in late 2026: an agent without
  `name` and `description` in its front matter is not loaded, and of two byte-identical files
  only one is listed. Your version may differ.
- **Word overlap is not meaning.** Two skills can share words and do different jobs. Read the
  pair before you remove one.
- **Hook commands are printed as written** in `settings.json`, cut to 120 characters. If a
  command line there carries a secret, it is in the output.
- Tested on Linux with Python 3.11, 3.12, 3.13 and 3.14.

## Development

```bash
bash scripts/check.sh
```

The gate runs the tests on invented data in temporary folders and scans the tracked files for
home paths, private addresses and mail addresses. See [CONTRIBUTING.md](CONTRIBUTING.md), and
[SECURITY.md](SECURITY.md) for what the tool touches and how to report a problem.

## License

MIT. See [LICENSE](LICENSE).

"""claude-kit-audit: what in a Claude Code set-up costs context, is unused, fails or is slow.

  claude-kit-audit skills                  cost and use of each skill, command and agent
  claude-kit-audit skills overlap FOLDER   a candidate skill against what is installed
  claude-kit-audit kit                     hooks, plugins, MCP servers, skills, rules and docs

Read only: the one file it writes is its scan cache in the user cache folder.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from claude_kit_audit import __version__, kit, skills
from claude_kit_audit.paths import Roots


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="claude-kit-audit",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=__version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config-dir",
        help="the Claude Code config folder (default: $CLAUDE_CONFIG_DIR, else ~/.claude)",
    )
    common.add_argument(
        "--days", type=int, default=30, help="the window of use, in days (default 30)"
    )
    common.add_argument("--json", action="store_true", help="print JSON instead of text")
    sub = ap.add_subparsers(dest="view", required=True)
    s = sub.add_parser("skills", parents=[common], help="cost and use of skills, commands, agents")
    s.add_argument("--all", action="store_true", help="list every item, not the 20 costliest")
    s.add_argument(
        "overlap",
        nargs="*",
        metavar="overlap FOLDER",
        help="compare a candidate skill (its folder or SKILL.md) with what is installed",
    )
    k = sub.add_parser("kit", parents=[common], help="use, errors and speed of the whole kit")
    k.add_argument("--force", action="store_true", help="drop the scan cache and read all again")
    args = ap.parse_args(argv)
    if args.days < 1:
        ap.error("--days must be 1 or more")
    roots = Roots.default(args.config_dir)

    if args.view == "kit":
        doc = kit.run(roots, args.days, args.force)
        print(json.dumps(doc, indent=1) if args.json else kit.render(doc, time.time()))
        return 0
    if args.overlap:
        if len(args.overlap) != 2 or args.overlap[0] != "overlap":
            ap.error("usage: claude-kit-audit skills overlap FOLDER")
        found = skills.overlap(Path(args.overlap[1]).expanduser(), roots, args.days)
        print(json.dumps(found, indent=1) if args.json else skills.overlap_text(found))
        return 1 if "error" in found else 0
    doc = skills.audit(roots, args.days)
    print(json.dumps(doc, indent=1) if args.json else skills.report(doc, None if args.all else 20))
    return 0


if __name__ == "__main__":
    sys.exit(main())

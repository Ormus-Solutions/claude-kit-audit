# Contributing

## The gate

```bash
bash scripts/check.sh
```

It must end with a line like this one, with the number of tests that ran:

```
check: 46 tests ok, ruff clean, scrub clean
```

The gate needs `python3` (3.11 or newer) and `git`. It uses `ruff` when it is installed and says
so when it is not. A change is ready when the gate is green on the commit you propose.

## Rules of this repository

1. **Read only.** The tool never changes a Claude Code set-up. The one file it writes is its scan
   cache in the user cache folder. A test proves both (`test_the_home_is_not_changed`).
2. **No transcript text.** Nothing from a message, a tool result or a hook's output may reach the
   output or the cache. A test proves it with a marker word
   (`test_no_transcript_text_reaches_the_output_or_the_cache`). A change that reads a new field
   of the transcripts adds that field to the table in the README.
3. **Standard library only.** No runtime dependencies. The tests use `unittest`.
4. **Invented data only.** Fixtures are made up: no real skill list, hook command, transcript,
   path, address or name. Never run the tests or the tool against a real home while you develop:
   use `tests/demo_home.py` and `HOME=/tmp/...`.
5. **Numbers in the README are measured.** The sample output comes from `tests/demo_home.py`. If
   a change alters that output, run it again and paste the new output.
6. **Every limit has a name.** A threshold is a constant at the top of its module, and the README
   table states it.

## Commits

`type(scope): imperative summary`, 72 characters at most, with a body that says why when the
change is not trivial. Types: `feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `style`, `chore`,
`build`, `ci`, `revert`. No emoji and no tool signatures.

## A bug report that helps

The command you ran, the output of `claude-kit-audit --version`, your Python version, and the
lines of `--json` output for the item that is wrong. Check that the lines hold nothing private
before you paste them: paths and hook commands are printed as they are on your machine.

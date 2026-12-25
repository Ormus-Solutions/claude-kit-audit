# Security

## What the tool touches

- It reads the Claude Code config folder, `.claude.json` and the transcripts. The table "What it
  reads, and what it keeps" in the [README](README.md) lists each source and what is taken.
- It writes one file: `scan.json` in its cache folder, readable by its owner only. The `skills`
  view writes nothing.
- It opens no network connection and starts no other program. With 32 or more transcripts to
  read, the `kit` view starts worker processes of itself.
- It has no runtime dependencies. The install fetches the build tool `hatchling`.

## What its output can hold

Names, sizes, counts, times, the paths of your skills, rules and docs, and each hook command as it
is written in `settings.json`, cut to 120 characters. `skills --json` also holds the description of
every skill, command and agent, in full. If a hook command carries a secret, the secret is in the
output. Read the output before you share it.

## Report a problem

A way to make the tool change a set-up, write outside its cache folder, or print or store
transcript text is a security problem here.

Report it in private: on the repository's Security tab, choose "Report a vulnerability". If that
button is not there, open an issue that says only that you have a report, without the details,
and wait for a private channel.

There are no releases. A fix lands on `main`.

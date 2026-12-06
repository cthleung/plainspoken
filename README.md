# plainspoken

Readability checks for Python repos and the prose around them: docstrings, comments, docs and pull request bodies. It runs as a Claude Code plugin, and the scanners also run on their own from a shell or in CI.

Every sentence should pass one test: would a person say it out loud to a colleague?

## What's in it

- **Prose rules as a Vale package.** The 19 rules in `styles/Plainspoken/` catch changelog shorthand ("gains", "is new."), stock metaphors, contrastive framing and other wording nobody says out loud. They also catch short sentences that restart on "It" or "So" when they belong with the sentence before, and sentences too long to say in one breath. `vale test` checks every rule against cases that must fire and cases that must stay quiet. `plainspoken-prose` runs them on the files a repo names, on Python comments and docstrings as well as markdown, and on a PR body piped in.
- **A Python code scanner** (`plainspoken-scan`) for names, docstrings, comments, function size and repeated code, with a ratchet that lets each file's counts only go down. Rules ruff already has are left to ruff.
- **An edit gate** that compares each file before and after an agent's edit, blocks the edit when it adds a new problem and tells the agent about any warnings once the edit is done. The same check runs on `git commit` through pre-commit or a plain git hook.
- **A clean-context edit pass** (`/plainspoken:plain-edit`) that rewrites a finished draft (a PR body or a doc) in a fresh session that sees only the draft and the method. It then checks that every name in backticks and every number survived.
- **A reviewer agent and a gold set** for the judgment calls a scanner can't make.
- **A skill** that loads the writing rules only when Claude is writing docs or comments in an opted-in repo, so the always-on text stays a few lines.

Each repo sets its own folders, rename glossary and frozen names in a `.readability.toml` file. A repo without one is left alone: the edit gate lets every edit through and nothing is added to the session, so the plugin can stay installed for your whole account. Everything runs on a normal Claude login, and the scanners cost no tokens.

## Install

```
claude plugin marketplace add cthleung/plainspoken
claude plugin install plainspoken@plainspoken
```

The plugin needs Python 3.11 or newer and nothing else. Vale (for the prose rules) and ruff are optional, and when either one is missing, the feature that needs it prints a one-line note and skips its check. [`docs/install.md`](docs/install.md) walks through setting up a fresh computer, including installing Vale on macOS, Windows and Linux, opting a repo in and adding the pre-commit hook. [`docs/readability.example.toml`](docs/readability.example.toml) shows every `.readability.toml` key.

## Development

```
python3 -m pip install -e ".[test]"
python3 -m pytest
vale sync
vale test --coverage styles/Plainspoken
```

The repo checks itself with its own `.readability.toml`. CI runs the tests and the Vale rule tests on Python 3.11 and 3.13, holds the code to its committed baseline with `plainspoken-scan --check` and lints its own docs.

# plainspoken

Readability checks for Python repos and the prose around them: docstrings, comments, docs and pull request bodies. It runs as a Claude Code plugin, and the scanners also run on their own from a shell or in CI.

Every sentence should pass one test: would a person say it out loud to a colleague?

## What's in it (planned)

- **Prose rules as a Vale package.** The rules catch changelog shorthand ("gains", "is new."), short sentences that restart on "It" or "So" when they belong with the sentence before, and wording nobody says out loud. `vale test` checks every rule against cases that must fire and cases that must stay quiet.
- **A Python code scanner** for names, docstrings, comments, function size and repeated code, with a ratchet that lets each file's counts only go down. Rules ruff already has are left to ruff.
- **An edit gate** that blocks an agent's edit when it adds a new problem, by comparing the file before and after the edit.
- **A clean-context edit pass** that rewrites a finished draft (a PR body or a doc) in a fresh session that sees only the draft and the method, then checks that every name in backticks and every number survived.
- **A reviewer agent and a gold set** for the judgment calls a scanner can't make.

Each repo sets its own folders, rename glossary and frozen names in a `.readability.toml` file. Everything runs on a normal Claude login, and the scanners cost no tokens.

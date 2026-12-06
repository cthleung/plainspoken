---
description: Edit a finished draft (a pull request body, a doc, an issue comment) into plain English in a clean context, and check that no name or number was lost.
argument-hint: "DRAFT.md [--out PATH] [--model MODEL] [--keep REGEX]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/plain_edit.sh":*)
---

Run this with the Bash tool, and give it up to ten minutes:

```
"${CLAUDE_PLUGIN_ROOT}/scripts/plain_edit.sh" $ARGUMENTS
```

The editor is a separate Claude session that sees only the draft and the plain-English method (no project rules or session history), so the draft has to be a file on disk that already holds every fact. It runs on Opus with the normal Claude login, and `--model` picks another Claude model. By default the edit goes next to the draft as `NAME.edited.md`, and `--out` writes it somewhere else. To leave lines exactly as they are for one run, pass `--keep REGEX` with a regex that matches them, once for each pattern. For the whole repo, add the patterns to `keep_patterns` in the `[prose]` table of `.readability.toml`.

Then go by what it printed:

- **Everything is still there:** compare the edit with the draft once to check the meaning didn't change, fix anything it listed under `leftover shorthand to check`, and use the edit.
- **It lists lost names, numbers or kept lines:** put each one back into the edit by hand, in the sentence it belongs to. Change nothing else.
- **No edit was written:** say so and use the draft as it is. Don't rewrite the draft yourself to make up for it.

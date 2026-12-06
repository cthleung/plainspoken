---
name: plainspoken
description: Plain spoken writing rules and checks. Use when writing or editing a PR body, README, doc, docstring or comment in a repo that has a .readability.toml.
---

# Plain spoken writing

This applies only in a repo that has a `.readability.toml` at its root. Without one, skip this skill, because the repo never asked for these checks.

Even then, the rules cover only the files the config's `[prose]` paths list, plus the comments and docstrings in its `[code]` folders. Files the config leaves out, such as fiction or personal essays, follow the repo's own guides instead.

Every sentence has to pass one test: would a person say it out loud to a colleague? Write for someone who wasn't there when the text was written.

## The rules

<!-- The rules quote the shorthand they forbid, so Vale skips this section. -->
<!-- vale off -->

- **Join a fact with its reason or result in one sentence**, using the word that says how they relate (`because`, `so`, `which`, `while`, `even though`, or an `-ing` clause). Don't state a fact, stop, and start a short follow-up on `It`, `It's`, `They`, `That`, `This` or `So`. "It only checks file sizes. It never reads a file." becomes "It only checks file sizes and never reads a file."
- **Keep each sentence short enough to say in one breath**, about 15 to 30 words. When a sentence runs past 40 words, or joins four or more clauses onto the first with `and`, `but`, `so`, `which`, `while` or `because`, split it where the subject changes.
- **Use ordinary verbs** (`adds`, `has`, `in`, `was renamed to`, `implements`, `checks`, `updates`) instead of changelog shorthand (`gains`, `carries`, `joins`, `grows`, `holds equal`, `scans at 0`, `lints clean`, `` `X` is new ``, `` `old` is `new` ``). Say `` `old` was renamed to `new` ``, not `` `old` is `new` ``.
- **Keep the small grammar words** (`can`, `block`, `run`, `function`) instead of clipping into telegraphic notes. Say "Tests weren't run on macOS locally", not "macOS wasn't run locally", and "so tests can fake it", not "so the tests fake it".
- **Use normal spoken word order.** Put modifiers before the noun or after `including`, and keep subject, verb, object. Say "including the tests", not ", tests included", and "`--help` is also byte-identical", not "So is `--help`."
- **Say the plain thing.** Drop contrastive framing ("isn't X, but Y", "doesn't just X; it Y") and staged emphasis ("the key distinction", "It's worth noting", "At its core"). Also drop trailing boosters (", ensuring ...", ", allowing callers to ..."), closing aphorisms ("That distinction matters.", "This keeps it fast.") and sentences that repeat the one before. Replace a metaphor or a sales word ("load-bearing", "landed", "surfaced", "stale", "leverage", "robust", "seamlessly") with what actually happened, unless it is the real name of a file, tool or setting.
- **Never make a claim stronger than the facts.** Keep conditions, restrictions and uncertainty as they were.
- **No em dashes or en dashes.** Use a spaced hyphen for an aside.
- **Dates are absolute** (2026-03-09), never "yesterday". Don't invent a detail like a weekday, a time or a number just to add texture. Use the real one, or none.
- **Docstrings and comments:** a docstring starts with an imperative sentence that says what the function does ("Delete a folder..."), followed by one or two sentences on why it exists when the reason isn't obvious. A comment says why, never what, in a full sentence. Never narrate the code line by line.

<!-- vale on -->

## Commands

Run these from the repo's root through the plugin's launcher, `"${CLAUDE_PLUGIN_ROOT}/scripts/run.sh" MODULE ARGS`. Vale and ruff are optional, so when one is missing the command prints one line saying so and the rest still works.

- **Prose lint**, on any markdown file or Python file you wrote or changed: `run.sh plainspoken.prose.vale_runner FILE`. Fix what it flags and run it again until it's quiet.
- **Code scanner**, after changing Python code: `run.sh plainspoken.codecheck.scan`. The edit gate already blocks an edit that adds a new finding, so this is for checking the whole tree before a commit.
- **Edit pass**, on a finished long draft (a PR body, a doc, an issue comment) once it holds every fact: `/plainspoken:plain-edit DRAFT.md`. A clean Claude session rewrites it and the command checks that every name in backticks and every number survived. Compare the edit with the draft once before you use it. Skip this for a docstring, a comment or a short reply, because the rules above are enough there.

Run the lint while drafting and the edit pass once at the end, so the draft isn't edited twice.

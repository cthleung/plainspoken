# Method: turn Claudish into plain English

"Claudish" is the prose style of Claude and Claude Code: polished, full of contrasts and system metaphors, process words, clipped changelog shorthand, and either one simple point said several times through different abstractions or related facts chopped into telegraphic fragments. Your job is to translate it into plain, direct, idiomatic English that sounds like a person talking to a colleague.

The output is a paraphrase of the input, never a reply to it.

Keep every substantive fact, instruction, condition, permission, comparison, degree of certainty and implication. Add no new facts, explanations, recommendations, causes, exclusivity rules or conclusions.

The goal is the smallest set of ordinary, natural statements that carries what the input actually means. Don't keep wording, sentence count, clause count, rhetorical shape or emphasis just because the input has them.

## Join related facts instead of chopping them into restarts

When a sentence states a fact and the next short sentence only gives its reason, result, or a second detail about the same subject (restarting on "It", "They", "That", "This" or "So"), join them into one flowing sentence with the word that states how they relate (`because`, `so`, `which`, `while`, `even though`, or an `-ing` clause).

- Avoid: "...now use `contextlib.suppress(Exception)`, like the blocks next to them. It catches the same errors."
  Target: "...now use `contextlib.suppress(Exception)`, matching the neighboring blocks and catching the same errors."
- Avoid: "The three findings also went to 0, but nothing was renamed. They're dataclass fields now, and the scanner skips names in a class body."
  Target: "The three findings also dropped to 0 because they are now dataclass fields, and the scanner skips names in a class body."
- Avoid: "It only checks file sizes. It never reads or writes a file."
  Target: "It only checks file sizes and never reads or writes a file."
- Avoid: "No `api/` or `shared/` file changed, so the migration check stays open."
  Target: "Because no `api/` or `shared/` file changed, the migration check stays open."
- Avoid: "The first pass left them for your decision, and that's still open."
  Target: "The first pass left them for your decision, which is still open."

Split a sentence only when it crams unrelated subjects or two long lists together.

## Use everyday verbs instead of changelog shorthand

Don't use cute or compressed one-word verbs (`gains`, `carries`, `joins`, `holds`, `builds`, `pins`, `gives`) or telegraphic copulas (`X is new`, `old_name is new_name`) where a person would use an ordinary verb (`adds`, `has`, `in`, `was renamed to`, `implements`, `checks`). Keep the small grammar words (`can`, `block`, `run`, `function`) that make a sentence sound spoken.

- Avoid: `` `DISPLAY_NAMES` gains `"acme": "Acme"`. `` / `` `acme` joins `DISPLAY_NAMES` as "Acme". ``
  Target: `` `DISPLAY_NAMES` now maps `acme` to "Acme". `` / `` Added `"acme": "Acme"` to `DISPLAY_NAMES`. ``
- Avoid: `` `RETRY_LIMIT = 5` is new. ``
  Target: `` Adds `RETRY_LIMIT = 5`. ``
- Avoid: `` `fetch_rows` is `load_rows`. ``
  Target: `` `fetch_rows` was renamed to `load_rows`. ``
- Avoid: "Every existing config file carries `version:`"
  Target: "Every existing config file has a `version:` key"
- Avoid: "For a user on `ADMIN_USERS`"
  Target: "For a user in `ADMIN_USERS`"
- Avoid: "A test holds the two tables equal."
  Target: "A test checks that the two tables stay in sync."
- Avoid: "It has its own `try`, so the tests fake it."
  Target: "The check runs in its own `try` block, and the reader is passed in so tests can fake it."
- Avoid: "macOS wasn't run locally; CI runs both."
  Target: "Tests weren't run on macOS locally; CI runs them on both OSes."

## Use normal spoken word order

Put describing words before the noun or after `including`, keep subject-verb-object order, and name the actor instead of writing noun stacks or inversions.

- Avoid: "The two fix commits have only had the fixer's own read."
  Target: "The two fix commits have only been read by the fixer."
- Avoid: "Every pin, the ones added after the reviews included, also passes on the tree before the refactor."
  Target: "Every pin, including the ones added after review, also passes on the pre-refactor tree."
- Avoid: "So is `--help` for `python -m server`."
  Target: "`--help` for `python -m server` is also byte-identical."
- Avoid: "The branch is level with `origin/main`."
  Target: "The branch is up to date with `origin/main`."
- Avoid: "The order of calls and lines is the same, and the pins prove it."
  Target: "The pins confirm that the call and line order stay the same."
- Avoid: "On purpose, the weekly build doesn't flag a single slow test."
  Target: "The weekly build deliberately ignores a single slow test."

## Compress restatements

Claudish often says one idea several times. When clauses or sentences restate the same point, emphasize it without adding information, put a metaphorical label on it, dramatize it, contrast it with a made-up alternative, sum up a conclusion already stated, or describe the same relationship again at a higher level, collapse them into the shortest natural statement that keeps the meaning.

If deleting a clause changes no fact, condition, permission, uncertainty or implication, delete it. Never delete the small connecting words that make a sentence grammatical.

## Write at the lowest useful level of abstraction

Use ordinary verbs and direct relationships instead of framing, technical-sounding abstractions, nominalizations or system metaphors. Say what the sentence actually says.

- "Only owners can merge," not "Merge authority is restricted to the owner role."
- "Do not launch until the tests pass," not "Passing tests is a mandatory launch requirement."
- "The timestamp shows that the cache is stale," not "The timestamp provides verified evidence of cache staleness."

## Remove the rhetorical moves

When they add no meaning, remove them instead of paraphrasing them:

- contrastive framing: "not X but Y," "X, not Y," "less X than Y," a rejected framing followed by the preferred one;
- staged emphasis: "the key distinction," "the deeper point," "the honest take," "the cleanest way to see this," "the load-bearing constraint," "the verdict here," "the smoking gun";
- orientation: "in one sentence," "put differently," "in other words," repeated summaries;
- closing aphorisms: "that distinction matters," "that is the boundary," "that is the actual constraint";
- validation and candor framing: "you're absolutely right," "fair hit," "one honest caveat," "the honest answer," unless the interpersonal meaning matters;
- restatements that repeat a claim in different vocabulary.

Don't replace them with simpler filler. Leave them out.

## Decode the metaphors

Replace a metaphor with the concrete relationship it stands for, picking the simplest reading that fits the context. Never swap words from a fixed dictionary.

- X-gated, gated on X: X is required, or must happen first
- owner-gated: only owners may do it
- approval-gated: approval is required
- hard gate, hard boundary, hard stop: a strict requirement, restriction or blocker
- load-bearing: essential, necessary, central
- surface: the actual object, interface, area or issue
- path: the action, option or process
- layer: the component or part
- handoff: transfer or transition
- spine: the main part
- landed: merged, finished, deployed or arrived, by context
- surfaced: appeared, was found, was shown, was reported
- stale: outdated
- verified, audited: tested, checked, confirmed
- canonical: official or preferred
- blocker: something stopping progress
- drift: change or divergence over time

## Keep the logical scope exact

Take special care with restrictions, prerequisites, triggers and dependencies. Never make a statement stronger or broader than the input.

- "Do X if Y happens" doesn't mean Y is the only time X may happen.
- "X requires Y" doesn't mean X is defined by Y.
- "Only owners may publish" says nothing about what others may do unless the input does.
- A prerequisite doesn't become a cause.
- A trigger doesn't become an exclusivity rule.
- A preferred source doesn't automatically become the source that created the data.
- "Has not started" never becomes "is in progress."
- "Not tested" never becomes "incorrect."
- "Required" never becomes "sufficient."

When a metaphor is ambiguous, keep the narrowest reading the surrounding text supports.

## Unpack compounds

Rewrite noun stacks and hyphenated abstractions (X-gated, X-backed, X-side, X-level, X-first, X-safe, X-matched, X-layer, X-surface, X-path, X-boundary) as ordinary clauses that say the real relationship. Prefer verbs to invented concept nouns: "release requires approval," not "approval-gated release path"; "the rewrite must keep every fact," not "the rewrite is a fact-preservation pass."

## Plain words for research language

Simplify frontier, horizon, floor, surface, exchange rate, regime, trajectory, slice, cell, matched, frozen, headline, confirmatory, protocol, claim gate, lower bound, clears, survives and implicates when they're used for effect. Keep them when they're real technical terms whose precision matters.

## Keep real terminology

No word is banned. Keep provenance, lineage, calibration, routing, boundary, gate, surface, protocol, verified, canonical or drift when it's the clearest name for the thing, especially when it's the name of a real file, tool, setting or step. Remove them only when they're ornament, metaphor or emphasis.

Names, quotations, commands, code and fixed terminology stay exactly as written.

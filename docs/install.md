# Installing plainspoken

This page takes a fresh computer from nothing to a repo that gets checked. The plugin only needs Python, Vale makes the prose rules work, and ruff is optional. Every step below was run against a small test repo, and the commands are the ones that worked there.

## What you need

| Tool | Version | What it's for | Required |
| --- | --- | --- | --- |
| Claude Code | a recent one | runs the plugin, the edit gate and the edit pass | yes, for the plugin |
| Python | 3.11 or newer | runs everything in the plugin, using only its standard library | yes |
| Vale | 3.24 or newer | the prose rules for docs, docstrings, comments and PR bodies | no, the prose checks skip themselves without it |
| ruff | any recent one | the hygiene rules the scanner leaves to it | no, the scan skips those rules and says so |
| pre-commit | any | runs the checks on `git commit` | no |

When Vale or ruff is missing, the feature that needs it prints one line saying it was skipped and the rest keeps working, so you can add them one at a time.

## 1. Python

Check what you have:

```
python3 --version
```

On Windows the command is `py --version`. You need 3.11 or newer. The plugin's launchers try `python3`, then `python`, then `py`, and use the first one that's new enough, so there's nothing to configure and no `pip install` for the plugin itself. If yours is older, install a newer one from python.org or with your package manager (`brew install python` on macOS).

## 2. The plugin

Run these in a terminal:

```
claude plugin marketplace add cthleung/plainspoken
claude plugin install plainspoken@plainspoken
```

Inside a Claude Code session the same two steps are `/plugin marketplace add cthleung/plainspoken` and `/plugin install plainspoken@plainspoken`. Start a new session afterwards so the hook loads, then check that it's there:

```
claude plugin list
```

You should see `plainspoken@plainspoken` with a status of enabled. The plugin has four parts:

- **The edit gate**, a pair of hooks around every Edit, Write and MultiEdit. The one before the edit stops an edit that adds a new problem, and the one after it tells Claude about any warnings the edit left.
- **The `plainspoken` skill**, which Claude loads when it writes or edits docs and comments, so the always-on text stays a few lines.
- **`/plainspoken:plain-edit`**, the clean-context edit pass for finished drafts. It needs the `claude` command on your PATH and runs on your normal Claude login.
- **The `code-smell-reviewer` agent**, which reads a diff for the judgment calls a scanner can't make.

### The plugin does nothing until a repo opts in

The plugin is installed for your whole account, so its hook runs in every repo you open. In a repo with no `.readability.toml` the gate lets every edit through without a word, nothing is added to the session and the skill tells Claude to skip itself. Install it once and only the repos you choose are checked.

## 3. Vale

Vale runs the prose rules. Install it with a package manager:

| System | Command |
| --- | --- |
| macOS | `brew install vale` |
| Windows | `winget install -e --id errata-ai.Vale`, or `choco install vale` |
| Linux | a package manager (`sudo snap install vale` or `sudo pacman -S vale`), or the release tarball below |

For the Linux tarball, download the Linux 64-bit file from the [Vale releases page](https://github.com/vale-cli/vale/releases), unpack it and put the `vale` program on your PATH:

```
VALE_VERSION=3.28.1
curl -sSfL -o vale.tar.gz "https://github.com/vale-cli/vale/releases/download/v${VALE_VERSION}/vale_${VALE_VERSION}_Linux_64-bit.tar.gz"
mkdir -p ~/.local/bin
tar -xzf vale.tar.gz -C ~/.local/bin vale
vale --version
```

Version 3.28.1 is the one plainspoken's tests run against. Anything from 3.24 on has the `vale test` command that the rule tests use.

### Download the Python grammar

Vale reads comments and docstrings in Python files through a small grammar file that doesn't come with Vale itself. Without it Vale can skip a one-line docstring, so plainspoken prints a note when the grammar is missing. Download it once with `--sync`, from the plugin's folder:

```
"$(ls -d ~/.claude/plugins/cache/plainspoken/plainspoken/*/ | tail -1)scripts/run.sh" plainspoken.prose.vale_runner --sync
```

A plugin update puts a fresh copy of the plugin in a new folder, so run the same line again after an update. After a pip install (see section 6) it's `plainspoken-prose --sync`, which puts the grammar next to the installed rules.

## 4. ruff (optional)

ruff checks the rules a general linter already has, like unused imports, bare excepts and line length. The scanner runs the `ruff` program it finds next to the Python that runs the scan (a pip install puts it there), or else in a folder on your PATH. Relative PATH entries are skipped, so a file called `ruff` or `ruff.py` in the repo being scanned never runs in its place:

```
python3 -m pip install ruff
```

On macOS `brew install ruff` works too. Skip this step and the scan prints `ruff isn't installed, so the ruff rules were skipped` and carries on with its own rules.

## 5. Opt a repo in

Put a file named `.readability.toml` at the root of the repo. This is the smallest useful one:

```toml
[code]
folders = ["shop"]

[names.glossary]
cfg = "settings"

[prose]
paths = ["*.md", "docs/**/*.md", "shop/**/*.py"]
```

`folders` lists the Python code the scanner and the gate read. The glossary maps each short name you want renamed to the name it usually becomes, and `paths` picks the files the Vale rules lint. A `.py` file in `paths` gets its comments and docstrings linted and never its code.

[`docs/readability.example.toml`](readability.example.toml) has every key with a comment. The ones you're most likely to want are:

| Key | What it does |
| --- | --- |
| `[code] done_folders` | folders whose code must stay completely clean, so any new finding blocks |
| `[code] exclude` | globs the scanner skips, such as vendored or generated code |
| `[code] tests` | the scanned folders that hold tests, so test functions skip `data-clump`, the tests and the code are compared apart, and each folder inside gets its own baseline file |
| `[code] baseline` | the folder for the ratchet's counts, `.readability/baseline` by default |
| `[names] frozen` | names something outside the code reads, so the scanner never asks to rename them |
| `[prose] exclude` | globs the Vale rules leave alone, such as fiction or quoted material |
| `[prose] banned_words` | words or phrases your repo bans on top of plainspoken's own `load-bearing`, reported as errors |
| `[prose] keep_patterns` | regexes for lines the edit pass leaves exact, on top of the issue links it always keeps |
| `[review] gold_set` | your own gold set for the reviewer's blind test, relative to the config |
| `[gate] enabled` | `false` turns the edit gate off and keeps the rest |

A banned word is matched as a whole word in any case, so `banned_words = ["synergy"]` flags "Synergy" but leaves "synergyish" alone. Your repo's words stay in its own config, and the only word plainspoken itself bans is `load-bearing`.

### Take the first baseline

The ratchet remembers how many problems each file has, and from then on a count can only go down. An existing repo has problems already, so record them once and commit the result:

```
plainspoken-scan --update-baseline --allow-raise
```

That writes `.readability/baseline/`, and the files in it belong in git. After that, `plainspoken-scan --check` exits 1 when any count differs from the baseline, and `plainspoken-scan --update-baseline` lowers the baseline after you fix things. `--allow-raise` lets counts go up, which an existing repo needs when it records the problems it already has, so keep it for the first baseline. You don't need it when you rename or move a file with findings, because the scanner treats the same counts turning up at a new path as a move. Without a baseline, both commands point you at it.

The baseline also records in `counted-rules.txt` whether ruff was installed when it was written. A computer without ruff and one with it can share the same baseline, because each check compares only the rules both of them counted, and prints one line saying so. A baseline folder with counts and no `counted-rules.txt` reads as counting both. With `[code] tests` set, an update that rewrites every count file in such a folder and still counts both leaves the file out, so a baseline another scanner keeps in the same layout stays as it is. A file that doesn't parse is skipped with one line naming it, and its counts stay as they were.

Everywhere this page says `plainspoken-scan`, `plainspoken-prose` and `plainspoken-gate`, you can run them after a pip install (section 6), or from the plugin's folder as `scripts/run.sh plainspoken.codecheck.scan` and `scripts/run.sh plainspoken.prose.vale_runner`.

## 6. Run the scanners from a shell, CI or pre-commit

Install the package with pip, which puts the `plainspoken-*` commands on your PATH. The package carries the Vale rules, the edit method and the reviewer's files, so it needs nothing else from the repo:

```
python3 -m pip install git+https://github.com/cthleung/plainspoken
plainspoken-prose --sync
```

`--sync` downloads Vale's Python grammar next to the installed rules. To work on plainspoken itself, clone it and use `python3 -m pip install -e ./plainspoken` instead, which reads the rules straight from the clone. Then, from any opted-in repo:

```
plainspoken-scan --all          # counts per rule and per folder
plainspoken-scan shop/cart.py   # the findings in one file
plainspoken-prose               # every file the config lints
plainspoken-prose --stdin       # lint a PR body piped in
```

### The pre-commit hook

[pre-commit](https://pre-commit.com) runs the checks on staged files. Add this to the repo's `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/cthleung/plainspoken
    rev: main
    hooks:
      - id: plainspoken-scan
      - id: plainspoken-prose
```

Put a tag in `rev` instead of `main` once the repo has one. pre-commit installs plainspoken into its own environment, and the package brings the Vale rules along, so both hooks work without a clone. The first hook stops a commit whose staged Python files add a code problem the last commit didn't have, and the second lints staged docs, comments and docstrings. Both stay silent in a repo without a `.readability.toml`, and the second one prints a one-line note and skips its check when Vale isn't installed. Vale itself isn't a Python package, so install it on the computer as section 3 shows.

The prose hook lints each staged file as a whole, so an older error in a file you touched stops the commit too, while warnings print without stopping it. To stop on warnings as well, add `args: [--strict]` under the hook's `id`. pre-commit's environment has no Python grammar, so the prose hook notes that and reads comments by their delimiters, which can miss a one-line docstring.

Without pre-commit, a plain git hook does the same job. Save this as `.git/hooks/pre-commit` and make it executable:

```
#!/bin/sh
plainspoken-gate --when commit
```

## 7. See that it works

**The scanner.** From the repo root, `plainspoken-scan --all` prints a count per rule. With a clean repo it prints `Total: 0`.

**The prose rules.** `plainspoken-prose` with no arguments lints every file the config names, and ends with a line like `plainspoken-prose: 1 error, 4 warning (...)`. To try one rule, pipe in a sentence:

```
printf 'The `total` gains a discount.\n' | plainspoken-prose --stdin
```

That prints one `Plainspoken.ChangelogVerb` warning. The rule only fires on a name in backticks, so the same sentence without them stays quiet.

**The edit gate.** In a Claude Code session in the opted-in repo, ask Claude to add a function with a one-letter variable to a file under one of your `folders`. The edit should be refused with a message that starts `plainspoken's code gate stopped this edit`. You can also feed the hook a payload by hand, which is useful when it seems quiet. From the repo root, with the plugin's `scripts/gate.sh`:

```
printf '{"tool_name":"Write","cwd":"%s","tool_input":{"file_path":"%s/shop/new.py","content":"q = 1\\n"}}' "$PWD" "$PWD" | /path/to/plainspoken/scripts/gate.sh; echo "exit $?"
```

Exit 2 and a message mean the gate blocked the edit, and exit 0 with nothing printed means it let the edit through. In a repo with no `.readability.toml` you always get exit 0 and nothing printed, which is how an inactive repo should look. The edit gate and the commit check don't run ruff, so ruff's rules are held to the baseline only by `plainspoken-scan --check`, which is why that scan belongs in CI.

**The edit pass.** `/plainspoken:plain-edit DRAFT.md` rewrites a finished draft in a fresh Claude session and reports any name in backticks or number that went missing.

## Troubleshooting

- **`no Python 3.11 or newer found`**: install a newer Python (section 1). On Windows check that `py -3.11 --version` works.
- **`Vale isn't installed, so the prose rules were skipped`**: install Vale (section 3). Nothing else breaks while it's missing.
- **`Vale's Python grammar isn't installed`**: run the `--sync` command from section 3.
- **`has an unknown key`**: a typo in `.readability.toml`. The warning names the key, and the rest of the file is still read.
- **The gate seems silent**: check that `.readability.toml` sits at the repo root, that the edited file is inside one of the `folders`, and that `[gate] enabled` isn't `false`. A broken config prints one line naming the file and lets the edit through.
- **`skipped 2 files that .readability.toml leaves out`**: the files you named sit outside the config's `[prose]` paths, or inside its `exclude`, so Vale never read them. Lint them with `--stdin` if you want them checked anyway.
- **`Vale couldn't read notes.md, so it was skipped`**: Vale refused that one file, often because its front matter isn't valid YAML. The other files were still linted.

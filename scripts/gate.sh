#!/bin/bash
# PreToolUse and PostToolUse hook: run the edit gate with the first Python 3.11 or newer that
# works, passing on any arguments (the PostToolUse hook adds `--when post`).
# Windows often has a "python3" that's only a Microsoft Store placeholder, and macOS may only have
# python3, so try the usual names. With no usable Python, or anything else out of place, this
# exits 0 without a word, because the hook runs in every repo on the account and most of them
# never asked for plainspoken. Only gate_hook.py itself can block an edit, with exit 2.
# Every command line ends in a comment, so a Windows checkout that turned the line endings into
# CRLF leaves each carriage return inside a comment, where bash ignores it.
# An empty, "." or other relative PATH entry points into the repo being edited, which could hold
# a planted python3, so only absolute entries are kept. A Python in an absolute folder inside the
# repo (an activated venv) is a choice the person made, so it stays. With no absolute entry
# left it stops, because bash searches the working folder when PATH is empty.
# The folder comes from the script's own path with builtins only, since PATH isn't checked yet.
SCRIPT="${BASH_SOURCE[0]}" #
case "$SCRIPT" in */*) FOLDER="${SCRIPT%/*}" ;; *) FOLDER=. ;; esac #
HERE="$(cd "$FOLDER" 2>/dev/null && pwd)" #
[ -n "$HERE" ] && [ -f "$HERE/gate_hook.py" ] || exit 0 #
set -f #
SAFE_PATH= #
OLD_IFS=$IFS #
IFS=: #
for ENTRY in $PATH; do #
  case "$ENTRY" in /*) SAFE_PATH="${SAFE_PATH:+$SAFE_PATH:}$ENTRY" ;; esac #
done #
IFS=$OLD_IFS #
set +f #
[ -n "$SAFE_PATH" ] || exit 0 #
PATH=$SAFE_PATH #
export PATH #
for PY in python3 python py; do #
  "$PY" -c "import sys; sys.exit(sys.version_info < (3, 11))" </dev/null >/dev/null 2>&1 && break #
  PY= #
done #
[ -n "$PY" ] || exit 0 #
exec "$PY" -I "$HERE/gate_hook.py" "$@" #

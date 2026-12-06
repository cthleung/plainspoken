#!/bin/bash
# Run one of plainspoken's modules from the plugin folder, without installing anything:
#   scripts/run.sh plainspoken.prose.plain_edit --help
# Windows often has a "python3" that's only a Microsoft Store placeholder, and macOS may only have
# python3, so try the usual names and use the first one that's Python 3.11 or newer.
# An empty, "." or other relative PATH entry points into the working folder, which could hold a
# planted python3, so only absolute entries are kept, for the module's own lookups too. bash
# searches the working folder when PATH is empty, so a PATH with no absolute entry stops here.
SCRIPT="${BASH_SOURCE[0]}"
case "$SCRIPT" in */*) FOLDER="${SCRIPT%/*}" ;; *) FOLDER=. ;; esac
HERE="$(cd "$FOLDER" && pwd)"
set -f
SAFE_PATH=
OLD_IFS=$IFS
IFS=:
for ENTRY in $PATH; do
  case "$ENTRY" in /*) SAFE_PATH="${SAFE_PATH:+$SAFE_PATH:}$ENTRY" ;; esac
done
IFS=$OLD_IFS
set +f
[ -n "$SAFE_PATH" ] || { echo "plainspoken: no Python 3.11 or newer found, so install one first."; exit 1; }
PATH=$SAFE_PATH
export PATH
for PY in python3 python py; do
  "$PY" -c "import sys; sys.exit(sys.version_info < (3, 11))" </dev/null >/dev/null 2>&1 && break
  PY=
done
[ -n "$PY" ] || { echo "plainspoken: no Python 3.11 or newer found, so install one first."; exit 1; }
exec "$PY" -I "$HERE/run_module.py" "$@"

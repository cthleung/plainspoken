#!/bin/bash
# Run the clean-context edit pass: `scripts/plain_edit.sh DRAFT.md [--out PATH] [--model MODEL]`.
# It hands the work to run.sh, which finds a Python 3.11 or newer and keeps stray files in the
# working folder off the import path.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$HERE/run.sh" plainspoken.prose.plain_edit "$@"

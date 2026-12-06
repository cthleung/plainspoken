"""Run a plainspoken module by name from the plugin folder, the way `python -m` would.

The launchers start Python with -I so a stray file in the user's working folder can't be
imported by mistake, and -I also leaves the plugin's own folder off the import path. This script
puts the plugin folder back and hands the rest of the command line to the module.
"""
from __future__ import annotations

import importlib.util
import runpy
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    """Run the module the first argument names, or print one line and return 1 if it is missing."""
    if len(sys.argv) < 2:
        print("plainspoken: say which module to run, like plainspoken.prose.plain_edit",
              file=sys.stderr)
        return 1
    module_name = sys.argv[1]
    sys.path.insert(0, str(PLUGIN_ROOT))
    try:
        found = importlib.util.find_spec(module_name) is not None
    except ImportError:
        found = False
    if not found:
        print(f"plainspoken: there's no module called {module_name}", file=sys.stderr)
        return 1
    # The module sees its own name as the program and only the arguments meant for it.
    sys.argv = [module_name, *sys.argv[2:]]
    runpy.run_module(module_name, run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

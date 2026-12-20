"""Append a second Python package directory for the model runtime."""

import os
import runpy
import sys

site, flag, module, *rest = sys.argv[1:]
if flag != "-m":
    raise SystemExit(__doc__)
sys.path.insert(0, os.getcwd())
sys.path.append(site)
sys.argv = [module, *rest]
runpy.run_module(module, run_name="__main__", alter_sys=True)

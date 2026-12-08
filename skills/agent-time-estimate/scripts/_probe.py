"""_probe.py - interpreter probe used by run.sh / run.cmd (PLAN 6.2).

Prints exactly one line: 'AE_PROBE_OK <sys.executable> <version>'.
The launcher asserts rc==0, non-empty stdout, prefix AE_PROBE_OK, and that
sys.executable is not under WindowsApps (the Store stub).
"""
import sys

print("AE_PROBE_OK " + sys.executable + " " + sys.version.split()[0])

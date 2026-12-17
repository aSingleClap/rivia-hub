#!/usr/bin/env python3
"""practice_run.py: Gate 5 practice runner for routines, skills and tools (Builder R1).

Run on the tablet by Grok Bot or the coordinator (never callable by Rivia; does not need the server):
    python3 tablet/ops/practice_run.py --routine NAME
    python3 tablet/ops/practice_run.py --skill NAME
    python3 tablet/ops/practice_run.py --tool NAME [--args '{"key": "value"}'] [--origin chat|routine]

Ignores switches. While practice_mode is active:
  - Every "acts" tool returns {"ok": true, "practice": true, "would_do": ...} without running,
    without creating a Confirm card, without Google writes, and without day-log rows.
  - Reads tools and Gemini calls run normally (still writing no day-log rows).
  - Nothing reaches the live notes table; the JSON log is printed to stdout and stored in
    ~/rivia/routines.db (practice_runs).
"""
import argparse
import json
import os
import sys

_TABLET_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _TABLET_DIR not in sys.path:
    sys.path.insert(0, _TABLET_DIR)
import rivia_paths  # noqa: E402
rivia_paths.add()

import rivia_connectors as connectors  # noqa: E402
import rivia_routines as routines  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one Gate 5 practice run (acting tools faked; no live notes or day-log rows).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--routine", metavar="NAME", help="Practice-run one routine by name.")
    mode.add_argument("--skill", metavar="NAME", help="Practice-run one skill by name.")
    mode.add_argument("--tool", metavar="NAME", help="Practice-run one tool by name.")
    parser.add_argument(
        "--origin",
        choices=("chat", "routine"),
        default="chat",
        help="Rules origin for direct --skill/--tool practice runs (default chat). --routine always uses routine.",
    )
    parser.add_argument(
        "--args",
        default=None,
        help="JSON object of tool arguments (only with --tool; defaults to '{}').",
    )

    ns = parser.parse_args(argv)

    tool_args = None
    if ns.args is not None:
        if ns.tool is None:
            print("practice_run: --args can only be used with --tool.", file=sys.stderr)
            return 1
        try:
            parsed = json.loads(ns.args)
        except ValueError as e:
            print("practice_run: --args is not valid JSON (%s)." % e, file=sys.stderr)
            return 1
        if not isinstance(parsed, dict):
            print("practice_run: --args must be a JSON object.", file=sys.stderr)
            return 1
        tool_args = parsed

    # Load connectors, skills and routines directly (no running server required).
    connectors.load_all()

    if ns.routine is not None:
        kind, target = "routine", ns.routine
    elif ns.skill is not None:
        kind, target = "skill", ns.skill
    else:
        kind, target = "tool", ns.tool

    try:
        log = routines.run_practice(kind, target, args=tool_args, origin=ns.origin)
    except ValueError as e:
        print("practice_run: %s" % e, file=sys.stderr)
        return 1

    print(json.dumps(log, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

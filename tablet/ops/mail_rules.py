#!/usr/bin/env python3
"""mail_rules.py: operator CLI for Jordan's mail sorting rules (T295).

Run on the tablet by Grok Bot or the coordinator (never callable by Rivia, never uses network):
    python3 tablet/ops/mail_rules.py --load FILE [--replace]
    python3 tablet/ops/mail_rules.py --show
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

import rivia_mail_sort as mail_sort  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Load or inspect Jordan's mail sorting rules in ~/rivia/routines.db (no network).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--load",
        metavar="FILE",
        help="Load rules from a JSON file into mail_rules.",
    )
    mode.add_argument(
        "--show",
        action="store_true",
        help="Show counts and senders currently stored in mail_rules and mail_waiting.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="With --load, clear existing mail_rules before loading FILE.",
    )

    args = parser.parse_args(argv)

    if args.show:
        if args.replace:
            print("mail_rules: --replace can only be used with --load.", file=sys.stderr)
            return 1
        print(json.dumps(mail_sort.show_rules(), indent=2, sort_keys=True))
        return 0

    if args.load is not None:
        try:
            with open(args.load, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            print("mail_rules: could not read %s (%s)" % (args.load, exc), file=sys.stderr)
            return 1
        try:
            res = mail_sort.load(data, replace=bool(args.replace))
        except ValueError as exc:
            print("mail_rules: %s" % exc, file=sys.stderr)
            return 1
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

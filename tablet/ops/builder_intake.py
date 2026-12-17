#!/usr/bin/env python3
"""builder_intake.py: coordinator/Grok Bot intake CLI for Rivia's blueprint requests (Builder B1).

Run on the tablet by Grok Bot or the coordinator (never callable by Rivia, never uses network):
    python3 tablet/ops/builder_intake.py --list
    python3 tablet/ops/builder_intake.py --export ID
    python3 tablet/ops/builder_intake.py --mark ID imported|declined|done [--note "..."]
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

import rivia_builder as builder  # noqa: E402


def _parse_positive_id(raw: str) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise ValueError("Request ID must be a positive integer, got %r." % (raw,))
    if val < 1:
        raise ValueError("Request ID must be a positive integer, got %r." % (raw,))
    return val


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect, export and mark Rivia's builder blueprint requests in ~/rivia/builder.db (no network).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--list",
        action="store_true",
        help="List open blueprint requests as JSON, with approved requests first.",
    )
    mode.add_argument(
        "--export",
        metavar="ID",
        help="Write a board-ready instructions draft for request ID to stdout.",
    )
    mode.add_argument(
        "--mark",
        nargs=2,
        metavar=("ID", "STATUS"),
        help="Mark request ID as imported, declined, or done.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="With --list, include imported, declined and done requests as well.",
    )
    parser.add_argument(
        "--note",
        default=None,
        help="Optional note when using --mark.",
    )

    args = parser.parse_args(argv)

    if args.list:
        statuses = None if args.all else builder.OPEN_STATUSES
        items = builder.list_requests(statuses=statuses, limit=200, approved_first=True)
        print(json.dumps(items, indent=2, sort_keys=True))
        return 0

    if args.export is not None:
        try:
            rid = _parse_positive_id(args.export)
        except ValueError as e:
            print("builder_intake: %s" % e, file=sys.stderr)
            return 1
        req = builder.get_request(rid)
        if req is None:
            print("builder_intake: no blueprint request #%d." % rid, file=sys.stderr)
            return 1
        sys.stdout.write(builder.format_board_draft(req))
        return 0

    if args.mark is not None:
        raw_id, new_status = args.mark
        try:
            rid = _parse_positive_id(raw_id)
        except ValueError as e:
            print("builder_intake: %s" % e, file=sys.stderr)
            return 1
        try:
            res = builder.mark_request(rid, new_status, note=args.note)
        except builder.BuilderError as e:
            print("builder_intake: %s" % e, file=sys.stderr)
            return 1
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

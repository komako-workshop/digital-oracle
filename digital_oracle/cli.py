"""Command line entry point: ``digital-oracle``.

    digital-oracle topics                      list the preset snapshot topics
    digital-oracle snapshot <topic>            signal cards as Markdown
    digital-oracle snapshot <topic> --json     the same, machine-readable
    digital-oracle snapshot <topic> --prompt   cards only, ready for a model prompt
    digital-oracle smoke [--only PROVIDER]     live health check of every source
    digital-oracle mcp                         MCP server on stdio, for a local agent
    digital-oracle mcp --transport http        MCP server over Streamable HTTP

Everything a subcommand prints goes to stdout; diagnostics go to stderr, so
``digital-oracle snapshot gold --json | jq`` always works.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from ._version import __version__


def _cmd_topics(args: argparse.Namespace) -> int:
    from .snapshots import list_topics

    topics = list_topics()
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": topic.id,
                        "title": topic.title,
                        "question": topic.question,
                        "description": topic.description,
                        "signals": list(topic.signal_names),
                    }
                    for topic in topics
                ],
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    width = max(len(topic.id) for topic in topics)
    for topic in topics:
        print(f"{topic.id:<{width}}  {topic.question}")
        print(f"{'':<{width}}  {topic.description}")
        print(f"{'':<{width}}  {len(topic.signals)} signal groups, {len(topic.derived)} derived cards")
        print()
    print("Run one with:  digital-oracle snapshot <topic> [--json | --prompt]")
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    from .snapshots import snapshot

    try:
        result = snapshot(args.topic, timeout_seconds=args.timeout)
    except ValueError as exc:
        print(f"digital-oracle: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    elif args.prompt:
        print(result.to_prompt())
    else:
        print(result.to_markdown(), end="")
    if not result.cards and not result.derived_cards:
        print("digital-oracle: no signal could be fetched; see the errors above", file=sys.stderr)
        return 1
    return 0


def _cmd_smoke(args: argparse.Namespace) -> int:
    from . import smoke

    return smoke.run(args)


def _cmd_mcp(args: argparse.Namespace) -> int:
    from . import mcp_server

    return mcp_server.run(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="digital-oracle",
        description="Market-implied signals from zero-API-key sources, as deterministic signal cards.",
    )
    parser.add_argument("--version", action="version", version=f"digital-oracle {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    topics = subparsers.add_parser("topics", help="list the preset snapshot topics")
    topics.add_argument("--json", action="store_true", help="print the topic list as JSON")
    topics.set_defaults(handler=_cmd_topics)

    snap = subparsers.add_parser(
        "snapshot",
        help="gather a topic's signals live and print deterministic signal cards",
        description="Gather a preset topic's signals in parallel and print them as signal cards.",
    )
    snap.add_argument("topic", help="topic id, e.g. recession, fed_rates, gold, btc_crypto, ai_bubble")
    output = snap.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="print the structured result as JSON")
    output.add_argument("--prompt", action="store_true", help="print only the card lines, for a model prompt")
    snap.add_argument(
        "--timeout", type=float, default=75.0, metavar="SECONDS",
        help="wall-clock cap for the whole snapshot (default: 75)",
    )
    snap.set_defaults(handler=_cmd_snapshot)

    smoke_parser = subparsers.add_parser(
        "smoke",
        help="live health check of every data source (PASS / STALE / SCHEMA-DRIFT / GEO-BLOCKED / UNREACHABLE / FAIL)",
    )
    from .smoke import add_arguments

    add_arguments(smoke_parser)
    smoke_parser.set_defaults(handler=_cmd_smoke)

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="run the Model Context Protocol server (stdio by default, or Streamable HTTP)",
        description="Serve Digital Oracle to any MCP client: topic snapshots, the 34 keyless sources, "
                    "prediction-market search and optional price history. Standard library only.",
    )
    from .mcp_server import add_arguments as add_mcp_arguments

    add_mcp_arguments(mcp_parser)
    mcp_parser.set_defaults(handler=_cmd_mcp)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    try:
        return int(handler(args))
    except KeyboardInterrupt:
        print("digital-oracle: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # `digital-oracle snapshot gold | head` closes stdout early; not an error.
        try:
            sys.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

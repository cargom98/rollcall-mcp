"""Command-line interface for the owner and connector configuration."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

from . import __version__


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        # argparse messages can echo user input.
        self.print_usage(sys.stderr)
        self.exit(2, "rollcall: invalid arguments; run with --help for usage." + chr(10))


def parser() -> argparse.ArgumentParser:
    p = Parser(prog="rollcall", description="Local inventory for AI bots.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Run the MCP server over stdio.")
    serve.add_argument("--role", choices=("agent", "admin"), default="agent")
    approve = sub.add_parser("approve", help="Approve a registered agent.")
    approve.add_argument("agent_id")
    listing = sub.add_parser("list", help="List registered agents.")
    listing.add_argument("--status", choices=("pending", "active", "rejected", "retired"))
    listing.add_argument("--section")
    export = sub.add_parser("export", help="Export the full inventory to stdout.")
    export.add_argument("--format", choices=("md", "json"), default="json")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    from .storage import Store
    from .validation import RollcallError

    os.umask(0o077)
    try:
        store = Store()
        if args.command == "serve":
            from .server import create_server, protect_logging

            server = create_server(args.role, store)
            protect_logging()
            server.run(transport="stdio")
        elif args.command == "approve":
            record = store.set_status(args.agent_id, "active")
            print(f"Approved {record['agent_id']} ({record['status']}).")
        elif args.command == "list":
            agents = store.list_agents(status=args.status, section=args.section)
            if not agents:
                print("No agents registered." if not (args.status or args.section) else "No matching agents.")
            else:
                print("AGENT_ID\tSTATUS\tSECTION\tNAME\tOWNER")
                for a in agents:
                    print("\t".join(a[k] for k in ("agent_id", "status", "section", "name", "owner")))
        elif args.command == "export":
            output = store.export(args.format)
            print(output, end='' if output.endswith(chr(10)) else chr(10))
        return 0
    except RollcallError as exc:
        print(f"rollcall: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError):
        print("rollcall: unable to access the database.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

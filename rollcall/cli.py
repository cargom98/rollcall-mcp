"""Command-line interface for the owner and connector configuration."""
from __future__ import annotations

import argparse
import json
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
    dashboard = sub.add_parser("dashboard", help="Write a read-only HTML dashboard from local data.")
    dashboard.add_argument("--out", required=True, help="Output HTML file path.")
    keys = sub.add_parser("admin-key", help="Create, list, or revoke admin keys (owner shell only).")
    key_sub = keys.add_subparsers(dest="key_command", required=True)
    create = key_sub.add_parser("create", help="Create a key and print it once to stdout.")
    create.add_argument("--label", required=True)
    create.add_argument("--scope", choices=("read", "manage"), required=True)
    create.add_argument("--agent-id", dest="agent_id", help="Bind this key to one admin bot id.")
    key_sub.add_parser("list", help="List key labels, scopes, and dates.")
    evaluation = sub.add_parser("eval", help="Score routing on the fixture evaluation set (temporary database).")
    evaluation.add_argument("--file", help="Path to routing.yaml (default: evals/routing.yaml in the source tree).")
    evaluation.add_argument("--verbose", action="store_true", help="List misses for each mode.")
    evaluation.add_argument(
        "--import-misses", action="store_true",
        help="Write confirmed routing misses to a reviewable candidates YAML file.",
    )
    evaluation.add_argument(
        "--promote-candidates", action="store_true",
        help="Move reviewed candidate cases whose expected name matches a fixture into routing.yaml.",
    )
    evaluation.add_argument(
        "--candidates",
        help="Path to routing.candidates.yaml (default: evals/routing.candidates.yaml).",
    )
    evaluation.add_argument(
        "--days", type=int,
        help="Limit imported misses to this many days. Default: all local history, or 3650 from a Worker.",
    )
    evaluation.add_argument(
        "--from-export",
        help="JSON file exported from routing_misses or GET /export/routing-misses.",
    )
    evaluation.add_argument(
        "--from-worker",
        help="Worker origin URL. Reads GET /export/routing-misses with an admin key from the environment.",
    )
    pending = sub.add_parser("pending", help="List or resolve queued profile changes for approved bots.")
    pending.add_argument(
        "action", nargs="?", choices=("approve", "reject"),
        help="Approve or reject a queued change. Omit to list pending changes.",
    )
    pending.add_argument("change_id", nargs="?", type=int, help="Pending change id.")
    pending.add_argument(
        "--status", choices=("pending", "approved", "rejected", "superseded"), default="pending",
        help="Status filter when listing. Default: pending.",
    )
    revoke = key_sub.add_parser("revoke", help="Revoke a key by label.")
    revoke.add_argument("--label", required=True)
    token = sub.add_parser("token", help="Reissue or revoke a bot identity token.")
    token.add_argument("action", choices=("reissue", "revoke"))
    token.add_argument("agent_id")
    claims = sub.add_parser("claims", help="List or resolve bot-token claims.")
    claims.add_argument("action", choices=("list", "approve", "reject"))
    claims.add_argument("claim_id", nargs="?", type=int, help="Claim id for approve or reject.")
    claims.add_argument(
        "--status", choices=("pending", "approved", "rejected", "collected"), default="pending",
        help="Status filter when listing. Default: pending.",
    )
    digest = sub.add_parser("digest", help="Print a compact health digest for a scheduled relay.")
    digest.add_argument(
        "--since", type=int, default=7,
        help="Window in days for newly stale bots, connector errors, and routing misses. Default: 7.",
    )
    digest.add_argument(
        "--format", choices=("json", "text"), default="json",
        help="json includes structured fields and a short summary. text prints only the summary.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    from .storage import Store
    from .validation import RollcallError

    os.umask(0o077)
    try:
        if args.command == "eval":
            from .evaluation import evaluate, format_results
            from .miss_import import (
                fetch_worker_export,
                import_misses,
                load_export_file,
                promote_candidates,
            )

            if args.import_misses and args.promote_candidates:
                raise RollcallError("Use --import-misses or --promote-candidates, not both.")
            if args.promote_candidates:
                if args.from_export or args.from_worker or args.days is not None:
                    raise RollcallError("Promote reads the candidates file only.")
                result = promote_candidates(eval_path=args.file, candidates_path=args.candidates)
                print(
                    f"Promoted {result['promoted']} case(s) into {result['eval_path']}. "
                    f"{result['remaining']} candidate(s) still need review "
                    f"({result['skipped_unmapped']} unmapped, {result['skipped_duplicate']} duplicate)."
                )
                return 0
            if args.import_misses:
                if args.from_export and args.from_worker:
                    raise RollcallError("Use --from-export or --from-worker, not both.")
                if args.from_export:
                    confirmed = load_export_file(args.from_export)
                elif args.from_worker:
                    confirmed = fetch_worker_export(args.from_worker, args.days)
                else:
                    store = Store()
                    confirmed = store.confirmed_routing_misses(args.days)["confirmed"]
                result = import_misses(
                    confirmed, eval_path=args.file, candidates_path=args.candidates,
                )
                print(
                    f"Wrote {result['added']} candidate case(s) to {result['path']}. "
                    f"Skipped {result['skipped_duplicate']} duplicate(s) and "
                    f"{result['skipped_invalid']} invalid request(s). "
                    "Review the file before promoting cases into routing.yaml."
                )
                return 0
            if args.from_export or args.from_worker or args.candidates or args.days is not None:
                raise RollcallError("Those flags apply only with --import-misses or --promote-candidates.")
            print(format_results(evaluate(args.file), verbose=args.verbose))
            return 0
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
        elif args.command == "admin-key":
            if args.key_command == "create":
                print(store.create_admin_key(args.label, args.scope, args.agent_id))
            elif args.key_command == "list":
                keys = store.list_admin_keys()
                if not keys:
                    print("No admin keys.")
                else:
                    columns = ("label", "scope", "agent_id", "created_at", "last_used_at", "revoked_at")
                    print("\t".join(("LABEL", "SCOPE", "AGENT_ID", "CREATED_AT", "LAST_USED_AT", "REVOKED_AT")))
                    for k in keys:
                        print("\t".join(k[c] or "-" for c in columns))
            elif args.key_command == "revoke":
                store.revoke_admin_key(args.label)
                print("Admin key revoked.")
        elif args.command == "export":
            output = store.export(args.format)
            print(output, end='' if output.endswith(chr(10)) else chr(10))
        elif args.command == "dashboard":
            from .dashboard import write_dashboard

            write_dashboard(store, args.out)
            print(f"Wrote dashboard to {args.out}.")
        elif args.command == "pending":
            if args.action is None:
                if args.change_id is not None:
                    raise RollcallError("List pending changes without a change id, or pass approve or reject.")
                changes = store.list_pending_changes(args.status)
                if not changes:
                    print("No pending changes." if args.status == "pending" else "No matching changes.")
                else:
                    print("ID\tAGENT_ID\tSTATUS\tREQUESTED_BY\tCREATED_AT")
                    for item in changes:
                        print("\t".join(str(item[k]) for k in (
                            "id", "agent_id", "status", "requested_by", "created_at",
                        )))
            else:
                if args.change_id is None:
                    raise RollcallError("Provide a pending change id.")
                decision = "approved" if args.action == "approve" else "rejected"
                result = store.resolve_pending_change(args.change_id, decision)
                if decision == "approved":
                    print(f"Approved change {result['change_id']} for {result['agent']['agent_id']}.")
                else:
                    print(f"Rejected change {result['change_id']} for {result['agent_id']}.")
        elif args.command == "token":
            if args.action == "reissue":
                result = store.reissue_bot_token(args.agent_id)
                print(
                    f"Revoked the bot token for {result['agent_id']}. "
                    "The bot must call claim_agent, then collect_token after approval."
                )
            else:
                store.revoke_bot_token(args.agent_id)
                print(f"Revoked bot token for {args.agent_id}.")
        elif args.command == "claims":
            if args.action == "list":
                if args.claim_id is not None:
                    raise RollcallError("List claims without a claim id, or pass approve or reject.")
                items = store.list_claims(args.status)
                if not items:
                    print("No pending claims." if args.status == "pending" else "No matching claims.")
                else:
                    print("ID\tAGENT_ID\tKIND\tSTATUS\tCODE\tCREATED_AT")
                    for item in items:
                        print("\t".join(str(item[k] or "-") for k in (
                            "id", "agent_id", "kind", "status", "verification_code", "created_at",
                        )))
            else:
                if args.claim_id is None:
                    raise RollcallError("Provide a claim id.")
                decision = "approved" if args.action == "approve" else "rejected"
                result = store.resolve_claim(args.claim_id, decision)
                print(f"{decision.capitalize()} claim {result['claim_id']} for {result['agent_id']}.")
        elif args.command == "digest":
            result = store.digest(args.since)
            if args.format == "text":
                print(result["summary"])
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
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

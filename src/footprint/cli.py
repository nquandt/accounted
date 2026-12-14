"""footprint command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, db, hibp, jdm, profile, rank, report
from .scan import scan as run_scan


def _connect(args):
    return db.connect(Path(args.db) if args.db else None)


def _my_addresses(args) -> list[str]:
    addrs = [a.lower() for a in (args.me or [])]
    if getattr(args, "use_profile", False):
        prof = profile.load(profile.ask_passphrase())
        addrs += [e.lower() for e in prof.emails]
    return sorted(set(addrs))


def _run_hibp(conn, accounts: list[str]) -> int:
    key = hibp.api_key()
    if not key:
        raise SystemExit(f"--hibp needs your API key in the {hibp.ENV_KEY} environment variable.")
    if not accounts:
        raise SystemExit("--hibp needs your addresses: pass --me ADDRESS or --use-profile.")
    print(f"Checking {len(accounts)} address(es) with Have I Been Pwned...", file=sys.stderr)
    breaches = hibp.lookup(accounts, key)
    rank.store_breaches(conn, breaches)
    return len(breaches)


def cmd_scan(args) -> int:
    if not args.inputs and not args.passwords:
        raise SystemExit("Give at least one mail export (MBOX/.eml/dir/zip) or --passwords CSV.")
    conn = _connect(args)
    mine = _my_addresses(args)

    def progress(n: int) -> None:
        print(f"  ...{n:,} messages", file=sys.stderr)

    result = run_scan(conn, args.inputs, args.passwords or [], mine, progress=progress)
    print(
        f"Read {result.messages_read:,} messages ({result.duplicates:,} duplicates or already scanned), "
        f"{result.password_entries:,} password-manager entries; "
        f"{result.services_touched:,} services updated.",
        file=sys.stderr,
    )
    if result.inferred_addresses:
        print(
            f"Guessed your addresses: {', '.join(result.my_addresses)} "
            "(override with --me or --use-profile).",
            file=sys.stderr,
        )
    if args.hibp:
        n = _run_hibp(conn, mine or result.my_addresses)
        print(f"Have I Been Pwned: {n} breach record(s).", file=sys.stderr)
    rank.refresh_rankings(conn, dormant_years=args.dormant_years)
    rows = rank.ranked(conn, include_newsletters=args.all)
    print()
    report.print_table(rows[: args.limit], sys.stdout)
    if len(rows) > args.limit:
        print(f"\n... {len(rows) - args.limit} more. See all with: footprint results --limit 0")
    return 0


def cmd_results(args) -> int:
    conn = _connect(args)
    rank.refresh_rankings(conn, dormant_years=args.dormant_years)
    rows = rank.ranked(conn, include_newsletters=args.all)
    if args.priority:
        wanted = set(args.priority)
        rows = [r for r in rows if rank.TIER_LABELS.get(r["priority_tier"]) in wanted]
    if args.csv:
        report.write_csv(rows, Path(args.csv))
        print(f"Wrote {len(rows)} rows to {args.csv}", file=sys.stderr)
    if args.json:
        report.write_json(rows, Path(args.json))
        print(f"Wrote {len(rows)} rows to {args.json}", file=sys.stderr)
    if not (args.csv or args.json):
        report.print_table(rows if args.limit == 0 else rows[: args.limit], sys.stdout)
    return 0


def cmd_show(args) -> int:
    conn = _connect(args)
    term = args.service.lower()
    row = conn.execute("SELECT * FROM services WHERE domain=?", (term,)).fetchone()
    if row is None:
        matches = conn.execute(
            "SELECT * FROM services WHERE lower(name) LIKE ? OR domain LIKE ? ORDER BY priority_tier, score DESC",
            (f"%{term}%", f"%{term}%"),
        ).fetchall()
        if not matches:
            print(f"No service matching {args.service!r}.", file=sys.stderr)
            return 1
        if len(matches) > 1:
            print("Several matches: " + ", ".join(m["domain"] for m in matches[:20]), file=sys.stderr)
        row = matches[0]
    report.print_detail(conn, row, sys.stdout)
    return 0


def cmd_hibp(args) -> int:
    conn = _connect(args)
    n = _run_hibp(conn, _my_addresses(args))
    rank.refresh_rankings(conn)
    print(f"Have I Been Pwned: {n} breach record(s) stored.")
    return 0


def cmd_update_jdm(args) -> int:
    dest, count = jdm.refresh(args.url)
    print(f"Saved {count} JustDeleteMe entries to {dest}")
    return 0


def cmd_profile(args) -> int:
    if args.action == "init":
        if profile.exists() and not args.force:
            raise SystemExit("A profile exists already. Use 'footprint profile edit', or init --force to replace it.")
        prof = _prompt_profile(profile.Profile())
        profile.save(prof, profile.ask_passphrase(confirm=True))
        print("Profile saved (encrypted).")
    elif args.action == "edit":
        passphrase = profile.ask_passphrase()
        prof = _prompt_profile(profile.load(passphrase))
        profile.save(prof, passphrase)
        print("Profile saved (encrypted).")
    elif args.action == "show":
        prof = profile.load(profile.ask_passphrase())
        for key, value in prof.__dict__.items():
            print(f"{key:18} {', '.join(value) if isinstance(value, list) else value}")
    return 0


def _prompt_profile(prof: profile.Profile) -> profile.Profile:
    print("Press Enter to keep the value in [brackets]. Separate several values with ';'.")
    for name, fld in prof.__dataclass_fields__.items():
        current = getattr(prof, name)
        shown = "; ".join(current) if isinstance(current, list) else current
        answer = input(f"{name.replace('_', ' ')} [{shown}]: ").strip()
        if not answer:
            continue
        if isinstance(current, list):
            setattr(prof, name, [v.strip() for v in answer.split(";") if v.strip()])
        else:
            setattr(prof, name, answer.upper() if name in ("state", "country") else answer)
    return prof


def cmd_wipe(args) -> int:
    path = Path(args.db) if args.db else db.paths.db_path()
    if not args.yes:
        raise SystemExit(f"This deletes {path} (scan results). Re-run with --yes to confirm.")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()
    print(f"Deleted {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="footprint",
        description="Find your old online accounts from local mail exports. Nothing leaves your computer.",
    )
    parser.add_argument("--version", action="version", version=f"footprint {__version__}")
    parser.add_argument("--db", help="database file (default: in the footprint data directory)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_me(p):
        p.add_argument("--me", action="append", metavar="ADDRESS", help="one of your email addresses (repeatable)")
        p.add_argument("--use-profile", action="store_true", help="take your addresses from the encrypted profile")

    p = sub.add_parser("scan", help="scan mail exports and password-manager CSVs for accounts")
    p.add_argument("inputs", nargs="*", type=Path, help="MBOX files, .eml files, directories or .zip archives")
    p.add_argument("--passwords", action="append", type=Path, metavar="CSV",
                   help="password manager or browser CSV export (repeatable)")
    add_me(p)
    p.add_argument("--hibp", action="store_true", help=f"also check Have I Been Pwned (needs {hibp.ENV_KEY})")
    p.add_argument("--dormant-years", type=float, default=2.0)
    p.add_argument("--limit", type=int, default=25, help="rows to print (default 25)")
    p.add_argument("--all", action="store_true", help="include newsletter-only senders")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("results", help="show or export the ranked list")
    p.add_argument("--limit", type=int, default=50, help="rows to print, 0 for all")
    p.add_argument("--all", action="store_true", help="include newsletter-only senders")
    p.add_argument("--priority", action="append", choices=list(rank.TIER_LABELS.values()))
    p.add_argument("--dormant-years", type=float, default=2.0)
    p.add_argument("--csv", help="write CSV to this file")
    p.add_argument("--json", help="write JSON to this file")
    p.set_defaults(func=cmd_results)

    p = sub.add_parser("show", help="details and evidence for one service")
    p.add_argument("service", help="domain or part of the name")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("hibp", help="check your addresses with Have I Been Pwned")
    add_me(p)
    p.set_defaults(func=cmd_hibp)

    p = sub.add_parser("update-jdm", help="download the latest JustDeleteMe data")
    p.add_argument("--url", default=jdm.JDM_URL)
    p.set_defaults(func=cmd_update_jdm)

    p = sub.add_parser("profile", help="manage your encrypted personal profile")
    p.add_argument("action", choices=["init", "edit", "show"])
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_profile)

    p = sub.add_parser("wipe", help="delete the scan database")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_wipe)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Windows consoles/pipes may not be UTF-8; never crash on a subject line.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (profile.ProfileError, hibp.HibpError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

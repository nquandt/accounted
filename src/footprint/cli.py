"""footprint command line."""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

from . import __version__, db, delistd, drafting, hibp, jdm, profile, rank, report, sender, tracker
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
    added = tracker.sync_from_services(conn)
    if added:
        print(f"Added {added} account(s) to the tracker.", file=sys.stderr)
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
            if key in profile.Profile.SECRET_FIELDS:
                value = "(set)" if value else ""
            print(f"{key:18} {', '.join(value) if isinstance(value, list) else value}")
    return 0


def _prompt_profile(prof: profile.Profile) -> profile.Profile:
    print("Press Enter to keep the value in [brackets]. Separate several values with ';'.")
    import getpass

    for name in prof.__dataclass_fields__:
        current = getattr(prof, name)
        if name in profile.Profile.SECRET_FIELDS:
            answer = getpass.getpass(f"{name.replace('_', ' ')} [{'unchanged' if current else 'not set'}]: ")
            if answer:
                setattr(prof, name, answer)
            continue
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


# ------------------------------------------------------------- Module 2


def cmd_ui(args) -> int:
    from .web.app import serve

    serve(Path(args.db) if args.db else None, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_import_delistd(args) -> int:
    conn = _connect(args)
    res = delistd.import_export(conn, Path(args.file))
    print(f"delistd: {res.brokers} brokers, {res.created} new, {res.changed} status change(s).")
    if res.unknown_stages:
        print(f"Unknown delistd stages (treated as 'found'): {', '.join(sorted(res.unknown_stages))}", file=sys.stderr)
    return 0


def _print_items(rows) -> None:
    if not rows:
        print("No items.")
        return
    print(f"{'id':>4}  {'type':12}  {'p':1}  {'status':22}  {'when':22}  title")
    for r in rows:
        when = (f"re-check {r['recheck_on']}" if r["status"] == "confirmed_deleted" and r["recheck_on"]
                else f"follow up {r['due_on']}" if r["due_on"] else "")
        print(f"{r['id']:>4}  {tracker.KIND_LABELS[r['kind']][:12]:12}  {r['priority']}  "
              f"{tracker.STATUS_LABELS[r['status']]:22}  {when:22}  {r['title']}")


def cmd_items(args) -> int:
    conn = _connect(args)
    tracker.refresh_due(conn)
    if args.sync:
        print(f"Added {tracker.sync_from_services(conn, include_newsletters=args.all)} account(s).")
    if args.add_defaults:
        print(f"Added {tracker.add_default_tasks(conn)} manual task(s).")
    if args.add_google:
        tracker.add_google_result(conn, args.add_google, args.title or "")
        print("Added Google result.")
    if args.add_task:
        tracker.upsert_item(conn, "manual", f"custom-{secrets.token_hex(4)}", args.add_task,
                            link=args.link, needs_manual=True)
        conn.commit()
        print("Added task.")
    rows = tracker.list_items(conn, kind=args.kind, status=args.status, query=args.q, open_only=args.open)
    if args.csv:
        tracker.export_csv(rows, args.csv)
        print(f"Wrote {len(rows)} items to {args.csv}", file=sys.stderr)
    else:
        _print_items(rows)
    return 0


def cmd_next(args) -> int:
    conn = _connect(args)
    actions = tracker.next_actions(conn, args.limit)
    if not actions:
        print("Nothing to do. Try 'footprint items --sync --add-defaults' or 'footprint import-delistd FILE'.")
    for i, a in enumerate(actions, 1):
        it = a.item
        print(f"{i:>2}. [{it['id']}] {it['title']}  ({tracker.KIND_LABELS[it['kind']]}, "
              f"{tracker.STATUS_LABELS[it['status']]})")
        print(f"    {a.reason}")
        if it["link"]:
            print(f"    {it['link']}")
    return 0


def cmd_status(args) -> int:
    conn = _connect(args)
    if tracker.get_item(conn, args.id) is None:
        raise SystemExit(f"No item {args.id}")
    tracker.set_status(conn, args.id, args.status, note=args.note or "", recheck_on=args.recheck_on)
    if args.notes is not None:
        tracker.set_notes(conn, args.id, args.notes)
    _print_items([tracker.get_item(conn, args.id)])
    return 0


def cmd_settings(args) -> int:
    conn = _connect(args)
    if args.set:
        key, _, value = args.set.partition("=")
        db.set_setting(conn, key.strip(), value.strip())
    for key in db.DEFAULT_SETTINGS:
        print(f"{key:24} {db.get_setting(conn, key)}")
    return 0


# ------------------------------------------------------------- Module 3


def _load_profile() -> profile.Profile:
    return profile.load(profile.ask_passphrase())


def cmd_draft(args) -> int:
    conn = _connect(args)
    tracker.sync_from_services(conn)
    item_ids: list[int] = list(args.item or [])
    for dom in args.domain or []:
        row = conn.execute("SELECT id FROM items WHERE kind='account' AND (key=? OR domain=?)", (dom, dom)).fetchone()
        if row is None:
            raise SystemExit(f"No tracked account for {dom}. Run 'footprint scan' or check 'footprint items'.")
        item_ids.append(row["id"])
    if args.eligible:
        item_ids += [r["id"] for r in drafting.eligible_items(conn)]
    if not item_ids:
        eligible = drafting.eligible_items(conn)
        print("Accounts with no self-serve delete button and no draft yet:")
        _print_items(eligible)
        print("\nDraft them with: footprint draft --eligible   (or --item ID / --domain DOMAIN)")
        return 0
    prof = _load_profile()
    out_dir = Path(args.eml_dir) if args.eml_dir else None
    for item_id in dict.fromkeys(item_ids):
        draft_id = drafting.create_draft(conn, item_id, args.template, to_addr=args.to)
        d = drafting.get_draft(conn, draft_id)
        path = drafting.write_eml(d, prof, out_dir)
        missing = "" if d["to_addr"] else "  (no recipient yet: find the privacy contact and add it)"
        print(f"draft #{draft_id}  {d['service_name']:24} -> {path}{missing}")
        if args.open:
            drafting.open_in_mail_app(path)
    print("\nThe .eml files contain your name: delete them when done. Nothing was sent.")
    return 0


def cmd_drafts(args) -> int:
    conn = _connect(args)
    rows = drafting.list_drafts(conn, args.status)
    if not rows:
        print("No drafts.")
    for d in rows:
        print(f"#{d['id']:<4} {d['status']:9} {d['service_name']:24} to={d['to_addr'] or '-':30} "
              f"account={d['account_email'] or '-'}")
    if args.set_to:
        draft_id, _, addr = args.set_to.partition("=")
        drafting.update_draft(conn, int(draft_id), to_addr=addr)
        print(f"Draft {draft_id}: recipient set to {addr}")
    print(f"\nSending allowance: {sender.remaining_today(conn)} left in the last 24 hours.")
    return 0


def cmd_send(args) -> int:
    conn = _connect(args)
    ids = args.ids or [d["id"] for d in drafting.list_drafts(conn, "draft") if d["to_addr"]]
    if not ids:
        raise SystemExit("No drafts with a recipient to send.")
    left = sender.remaining_today(conn)
    if len(ids) > left:
        raise SystemExit(f"{len(ids)} drafts selected but only {left} may be sent in the next 24 hours. "
                         "Pass fewer ids.")
    prof = _load_profile()
    for i in ids:
        d = drafting.get_draft(conn, i)
        if d is None or d["status"] != "draft":
            raise SystemExit(f"Draft {i} is not an unsent draft.")
        r = drafting.render_draft(d, prof)
        print("=" * 72)
        print(f"Draft #{i}  To: {r.to_addr}  From: {prof.smtp_from}\nSubject: {r.subject}\n")
        print(r.body)
    print("=" * 72)
    if args.dry_run:
        print("Dry run: nothing sent.")
        return 0
    answer = input(f"Type SEND to approve and send these {len(ids)} email(s) now: ")
    if answer.strip() != "SEND":
        print("Not sent.")
        return 1
    batch_id = sender.approve_batch(conn, ids, approved_by="cli")
    result = sender.send_batch(conn, batch_id, prof)
    print(f"Sent {len(result.sent)}; failed {len(result.failed)}.")
    for k, v in result.failed.items():
        print(f"  #{k}: {v}")
    return 0 if not result.failed else 1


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

    # Module 2
    p = sub.add_parser("ui", help="open the local web UI (127.0.0.1 only)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("import-delistd", help="import broker status from a delistd JSON export")
    p.add_argument("file", type=Path, help="from: delistd export --format json -o FILE")
    p.set_defaults(func=cmd_import_delistd)

    p = sub.add_parser("items", help="list, filter, add or export tracker items")
    p.add_argument("--kind", choices=tracker.KINDS)
    p.add_argument("--status", choices=tracker.STATUSES)
    p.add_argument("--open", action="store_true", help="only items still needing work")
    p.add_argument("-q", help="search text")
    p.add_argument("--csv", help="export to this CSV file")
    p.add_argument("--sync", action="store_true", help="add accounts from scan results")
    p.add_argument("--all", action="store_true", help="with --sync: include newsletter-only senders")
    p.add_argument("--add-defaults", action="store_true", help="add credit-freeze / IRS IP PIN / opt-out tasks")
    p.add_argument("--add-google", metavar="URL", help="add a Google 'Results about you' removal")
    p.add_argument("--add-task", metavar="TITLE", help="add a manual task")
    p.add_argument("--title", help="title for --add-google")
    p.add_argument("--link", help="link for --add-task")
    p.set_defaults(func=cmd_items)

    p = sub.add_parser("next", help="the next actions to take")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("status", help="change an item's status")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=tracker.STATUSES)
    p.add_argument("--note")
    p.add_argument("--notes", help="replace the item's notes")
    p.add_argument("--recheck-on", metavar="YYYY-MM-DD")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("settings", help="show or change non-personal settings")
    p.add_argument("--set", metavar="KEY=VALUE")
    p.set_defaults(func=cmd_settings)

    # Module 3
    p = sub.add_parser("draft", help="draft deletion-request emails as .eml files (never sends)")
    p.add_argument("--item", type=int, action="append", help="tracker item id (repeatable)")
    p.add_argument("--domain", action="append", help="account domain (repeatable)")
    p.add_argument("--eligible", action="store_true", help="every account with no self-serve delete and no draft")
    p.add_argument("--template", choices=drafting.TEMPLATES, default="auto",
                   help="auto picks from your profile's country/state")
    p.add_argument("--to", help="recipient address (default: JustDeleteMe's, if known)")
    p.add_argument("--eml-dir", help="where to write .eml files (default: the footprint data dir)")
    p.add_argument("--open", action="store_true", help="open each draft in your mail app")
    p.set_defaults(func=cmd_draft)

    p = sub.add_parser("drafts", help="list drafts; set a recipient")
    p.add_argument("--status", choices=["draft", "approved", "sent", "failed", "discarded"])
    p.add_argument("--set-to", metavar="ID=ADDRESS", help="set a draft's recipient")
    p.set_defaults(func=cmd_drafts)

    p = sub.add_parser("send", help="review, approve and send drafts via SMTP (Proton Bridge)")
    p.add_argument("ids", nargs="*", type=int, help="draft ids (default: all drafts that have a recipient)")
    p.add_argument("--dry-run", action="store_true", help="show the emails, send nothing")
    p.set_defaults(func=cmd_send)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Windows consoles/pipes may not be UTF-8; never crash on a subject line.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (profile.ProfileError, hibp.HibpError, sender.SendError, FileNotFoundError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # e.g. piped into `head`
        return 0


if __name__ == "__main__":
    sys.exit(main())

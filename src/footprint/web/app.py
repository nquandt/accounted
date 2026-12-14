"""Local web UI (Modules 2 and 3).

Security model for a UI with no login, running on 127.0.0.1:

* The server only ever binds to 127.0.0.1 (see ``serve``).
* Every request needs a per-launch random token: the start URL carries it once
  and it is then kept in a SameSite=Strict, HttpOnly cookie. Other local users
  and other websites in your browser cannot use the UI without it.
* The Host header must be 127.0.0.1/localhost (stops DNS-rebinding attacks).
* Every POST needs a CSRF token and a same-origin Origin header, if one is sent.
* A strict Content-Security-Policy: no third-party scripts, styles or frames.
* The profile passphrase, once entered, stays in this process's memory only.
"""

from __future__ import annotations

import io
from typing import Awaitable, Callable
import secrets
import sqlite3
import tempfile
from datetime import date
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, quote

from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .. import db, delistd, drafting, profile, rank, report, sender, tracker
from ..db import loads

COOKIE = "footprint_session"


class State:
    def __init__(self, db_path: Path | None, token: str):
        self.db_path = db_path
        self.token = token
        self.csrf = secrets.token_urlsafe(24)
        self.profile: profile.Profile | None = None
        self.passphrase: str | None = None  # kept to re-save profile edits; memory only


def create_app(db_path: Path | None = None, token: str | None = None, port: int = 8765) -> Starlette:
    st = State(db_path, token or secrets.token_urlsafe(32))
    pkg = resources.files("footprint.web")
    templates = Jinja2Templates(directory=str(pkg / "templates"))
    templates.env.globals.update(
        STATUS_LABELS=tracker.STATUS_LABELS, KIND_LABELS=tracker.KIND_LABELS, STATUSES=tracker.STATUSES,
        KINDS=tracker.KINDS, TIER_LABELS=rank.TIER_LABELS, TEMPLATES=drafting.TEMPLATES,
    )
    routes: list = []

    def get(path: str):
        def deco(fn: Callable[[Request], Awaitable[Response]]):
            routes.append(Route(path, fn, methods=["GET"]))
            return fn
        return deco

    def post(path: str):
        def deco(fn: Callable[[Request], Awaitable[Response]]):
            routes.append(Route(path, fn, methods=["POST"]))
            return fn
        return deco

    def conn() -> sqlite3.Connection:
        return db.connect(st.db_path)

    async def form(request: Request) -> dict[str, str]:
        f = await request.form()
        return {k: v for k, v in f.items() if isinstance(v, str)}

    def int_param(request: Request, name: str) -> int:
        try:
            return int(request.path_params[name])
        except (KeyError, ValueError):
            raise HTTPException(404) from None

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        ctx.setdefault("unlocked", st.profile is not None)
        ctx.setdefault("flash", request.query_params.get("msg"))
        return templates.TemplateResponse(request, name, {"csrf": st.csrf, **ctx})

    def back(url: str, msg: str | None = None) -> RedirectResponse:
        if msg:
            base, hash_, frag = url.partition("#")
            sep = "&" if "?" in base else "?"
            url = f"{base}{sep}msg={quote(msg[:500])}{hash_}{frag}"
        return RedirectResponse(url, status_code=303)

    # ----------------------------------------------------------------- pages

    @get("/")
    async def home(request: Request):
        return RedirectResponse("/next", status_code=303)

    @get("/next")
    async def next_page(request: Request):
        c = conn()
        actions = tracker.next_actions(c, 10)
        counts = tracker.counts(c)
        return page(request, "next.html", actions=actions, counts=counts, total=sum(counts.values()),
                    today=date.today().isoformat())

    def _filters(request: Request) -> dict:
        qp = request.query_params
        return {
            "kind": qp.get("kind") or None,
            "status": qp.get("status") or None,
            "query": (qp.get("q") or "").strip() or None,
            "open_only": qp.get("open") == "1",
        }

    @get("/items")
    async def items_page(request: Request):
        f = _filters(request)
        return page(request, "items.html", items=tracker.list_items(conn(), **f), f=f, qs=request.url.query)

    @get("/items/rows")
    async def items_rows(request: Request):
        return page(request, "_rows.html", items=tracker.list_items(conn(), **_filters(request)))

    @get("/items.csv")
    async def items_csv(request: Request):
        buf = io.StringIO()
        tracker.export_csv(tracker.list_items(conn(), **_filters(request)), buf)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=footprint-items.csv"})

    @post("/items/sync")
    async def items_sync(request: Request):
        n = tracker.sync_from_services(conn())
        return back("/items", f"Added {n} account(s) from your scan results.")

    @post("/items/defaults")
    async def items_defaults(request: Request):
        n = tracker.add_default_tasks(conn())
        return back("/items?kind=manual", f"Added {n} manual task(s).")

    @post("/items/new")
    async def items_new(request: Request):
        f = await form(request)
        kind, title, link, action = (f.get(k, "").strip() for k in ("kind", "title", "link", "action"))
        c = conn()
        if kind == "google_results":
            if not link.startswith(("http://", "https://")):
                return back("/items", "A Google result needs the result's URL.")
            item_id = tracker.add_google_result(c, link, title)
        elif kind == "manual":
            if not title:
                return back("/items", "Give the task a title.")
            item_id = tracker.upsert_item(c, "manual", f"custom-{secrets.token_hex(4)}", title,
                                          link=link or None, action=action or None, needs_manual=True)
            c.commit()
        else:
            return back("/items", "Accounts come from scans and brokers from delistd.")
        return back(f"/items/{item_id}")

    @get("/items/{item_id:int}")
    async def item_page(request: Request):
        item_id = int_param(request, "item_id")
        c = conn()
        item = tracker.get_item(c, item_id)
        if item is None:
            raise HTTPException(404)
        service = evidence = None
        if item["service_id"]:
            service = c.execute("SELECT * FROM services WHERE id=?", (item["service_id"],)).fetchone()
            evidence = c.execute("SELECT * FROM evidence WHERE service_id=? ORDER BY date",
                                 (item["service_id"],)).fetchall()
        drafts = c.execute("SELECT * FROM drafts WHERE item_id=? ORDER BY id DESC", (item_id,)).fetchall()
        return page(request, "item.html", item=item, events=tracker.events(c, item_id), service=service,
                    evidence=evidence, drafts=drafts, addresses=loads(service["addresses"], []) if service else [],
                    breaches=loads(service["breaches"], []) if service else [],
                    signals=report._signals(service) if service else "")

    @post("/items/{item_id:int}/status")
    async def item_status(request: Request):
        item_id = int_param(request, "item_id")
        f = await form(request)
        status = f.get("status", "")
        if status not in tracker.STATUSES:
            raise HTTPException(400, "bad status")
        c = conn()
        if tracker.get_item(c, item_id) is None:
            raise HTTPException(404)
        tracker.set_status(c, item_id, status, note=f.get("note", "").strip(),
                           recheck_on=f.get("recheck_on") or None)
        if f.get("row"):  # HTMX inline change from the table: return the new row
            return page(request, "_rows.html", items=[tracker.get_item(c, item_id)])
        return back(f"/items/{item_id}", "Status updated.")

    @post("/items/{item_id:int}/notes")
    async def item_notes(request: Request):
        f = await form(request)
        tracker.set_notes(conn(), int_param(request, "item_id"), f.get("notes", ""))
        return HTMLResponse('<span class="saved">Saved</span>')

    @post("/items/{item_id:int}/delete")
    async def item_delete(request: Request):
        tracker.delete_item(conn(), int_param(request, "item_id"))
        return back("/items", "Item deleted.")

    # -------------------------------------------------------------- services

    @get("/services")
    async def services_page(request: Request):
        c = conn()
        show_all = request.query_params.get("all") == "1"
        rows = report.as_dicts(rank.ranked(c, include_newsletters=show_all))
        tracked = {r[0] for r in c.execute("SELECT key FROM items WHERE kind='account'")}
        return page(request, "services.html", rows=rows, tracked=tracked, show_all=show_all)

    @post("/services/track")
    async def services_track(request: Request):
        f = await form(request)
        c = conn()
        s = c.execute("SELECT * FROM services WHERE domain=?", (f.get("domain", ""),)).fetchone()
        if s is None:
            raise HTTPException(404)
        link, action, manual = tracker.account_action(s)
        item_id = tracker.upsert_item(c, "account", s["domain"], s["name"], domain=s["domain"], service_id=s["id"],
                                      priority=s["priority_tier"] or 4, link=link, action=action,
                                      needs_manual=manual, source="scan")
        c.commit()
        return back(f"/items/{item_id}")

    # --------------------------------------------------------------- delistd

    @post("/import-delistd")
    async def import_delistd(request: Request):
        f = await request.form(max_part_size=200 * 1024 * 1024)
        upload = f.get("file")
        if not isinstance(upload, UploadFile):
            return back("/items?kind=broker", "Choose a delistd JSON export to import.")
        data = await upload.read()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "export.json"
            p.write_bytes(data)
            try:
                res = delistd.import_export(conn(), p)
            except ValueError as exc:
                return back("/items?kind=broker", str(exc))
        msg = f"delistd: {res.brokers} brokers, {res.created} new, {res.changed} status change(s)."
        if res.unknown_stages:
            msg += f" Unknown stages: {', '.join(sorted(res.unknown_stages))}."
        return back("/items?kind=broker", msg)

    # ---------------------------------------------------------------- unlock

    def _safe_next(target: str, default: str) -> str:
        return target if target.startswith("/") and not target.startswith("//") else default

    @get("/unlock")
    async def unlock_page(request: Request):
        return page(request, "unlock.html", exists=profile.exists(),
                    next=_safe_next(request.query_params.get("next", "/drafts"), "/drafts"))

    @post("/unlock")
    async def unlock(request: Request):
        f = await form(request)
        try:
            st.profile = profile.load(f.get("passphrase", ""))
            st.passphrase = f.get("passphrase", "")
        except profile.ProfileError as exc:
            return back("/unlock", str(exc))
        return back(_safe_next(f.get("next", "/drafts"), "/drafts"), "Profile unlocked.")

    @post("/lock")
    async def lock(request: Request):
        st.profile = None
        st.passphrase = None
        return back("/next", "Profile locked.")

    # ---------------------------------------------------------------- drafts

    @get("/drafts")
    async def drafts_page(request: Request):
        c = conn()
        prof = st.profile
        return page(
            request, "drafts.html",
            drafts=drafting.list_drafts(c), eligible=drafting.eligible_items(c),
            remaining=sender.remaining_today(c), cap=db.get_setting(c, "daily_send_cap"),
            auto_template=drafting.template_label(drafting.choose_template(prof), prof) if prof else None,
        )

    @post("/drafts/new")
    async def drafts_new(request: Request):
        f = await form(request)
        try:
            draft_id = drafting.create_draft(conn(), int(f.get("item_id", "0")), f.get("template", "auto"))
        except (KeyError, ValueError) as exc:
            return back("/drafts", f"Could not create draft: {exc}")
        return back(f"/drafts#d{draft_id}", "Draft created.")

    @post("/drafts/new-eligible")
    async def drafts_new_eligible(request: Request):
        c = conn()
        items = drafting.eligible_items(c)
        for it in items:
            drafting.create_draft(c, it["id"])
        return back("/drafts", f"Created {len(items)} draft(s).")

    @post("/drafts/{draft_id:int}/edit")
    async def drafts_edit(request: Request):
        draft_id = int_param(request, "draft_id")
        f = await form(request)
        try:
            drafting.update_draft(conn(), draft_id, to_addr=f.get("to_addr", ""),
                                  account_email=f.get("account_email", ""), username=f.get("username", ""),
                                  template=f.get("template", "auto"))
        except ValueError as exc:
            return back("/drafts", str(exc))
        return back(f"/drafts#d{draft_id}", "Draft saved.")

    @post("/drafts/{draft_id:int}/discard")
    async def drafts_discard(request: Request):
        try:
            drafting.update_draft(conn(), int_param(request, "draft_id"), status="discarded")
        except ValueError as exc:
            return back("/drafts", str(exc))
        return back("/drafts", "Draft discarded.")

    def _need_profile(path: str) -> RedirectResponse | None:
        if st.profile is None:
            return back(f"/unlock?next={quote(path)}", "Unlock your profile to render drafts (it holds your name).")
        return None

    def _draft(request: Request) -> sqlite3.Row:
        d = drafting.get_draft(conn(), int_param(request, "draft_id"))
        if d is None:
            raise HTTPException(404)
        return d

    @get("/drafts/{draft_id:int}/preview")
    async def drafts_preview(request: Request):
        if (r := _need_profile(request.url.path)):
            return r
        d = _draft(request)
        try:
            rendered = drafting.render_draft(d, st.profile)
        except ValueError as exc:
            return back("/drafts", str(exc))
        return page(request, "preview.html", d=d, r=rendered, mailto=drafting.mailto_link(rendered))

    @post("/drafts/{draft_id:int}/eml")
    async def drafts_eml(request: Request):
        if (r := _need_profile("/drafts")):
            return r
        d = _draft(request)
        f = await form(request)
        try:
            path = drafting.write_eml(d, st.profile)
        except ValueError as exc:
            return back("/drafts", str(exc))
        if f.get("open_app"):
            drafting.open_in_mail_app(path)
            return back(f"/drafts#d{d['id']}", f"Opened {path.name} in your mail app.")
        return back(f"/drafts#d{d['id']}", f"Saved {path}")

    @post("/drafts/{draft_id:int}/mark-sent")
    async def drafts_mark_sent(request: Request):
        """You sent it yourself from your mail app."""
        d = _draft(request)
        if d["status"] != "draft":
            return back("/drafts", "Only unsent drafts can be marked as sent.")
        c = conn()
        c.execute("UPDATE drafts SET status='sent', sent_at=? WHERE id=?", (tracker.now_iso(), d["id"]))
        tracker.set_status(c, d["item_id"], "requested", note="deletion request sent by hand")
        return back("/drafts", "Marked as sent.")

    async def _ids(request: Request) -> tuple[list[int], dict]:
        f = await request.form()
        ids = []
        for v in f.getlist("ids"):
            try:
                ids.append(int(v))
            except (TypeError, ValueError):
                raise HTTPException(400, "bad draft id") from None
        return ids, {k: v for k, v in f.items() if isinstance(v, str)}

    @post("/drafts/review")
    async def drafts_review(request: Request):
        if (r := _need_profile("/drafts")):
            return r
        ids, _ = await _ids(request)
        if not ids:
            return back("/drafts", "Select at least one draft.")
        c = conn()
        items = []
        for i in ids:
            d = drafting.get_draft(c, i)
            if d is None or d["status"] != "draft":
                return back("/drafts", f"Draft {i} cannot be sent.")
            try:
                items.append((d, drafting.render_draft(d, st.profile)))
            except ValueError as exc:
                return back("/drafts", str(exc))
        p = st.profile
        return page(request, "review.html", items=items, remaining=sender.remaining_today(c),
                    smtp_ready=bool(p.smtp_from and p.smtp_username and p.smtp_password), smtp_from=p.smtp_from,
                    host=db.get_setting(c, "smtp_host"), port=db.get_setting(c, "smtp_port"))

    @post("/drafts/send")
    async def drafts_send(request: Request):
        if (r := _need_profile("/drafts")):
            return r
        ids, f = await _ids(request)
        if f.get("confirm") != "yes":
            return back("/drafts", "Not sent: tick the approval box.")
        c = conn()
        try:
            batch_id = sender.approve_batch(c, ids, approved_by="ui")
            result = sender.send_batch(c, batch_id, st.profile)
        except sender.SendError as exc:
            return back("/drafts", f"Not sent: {exc}")
        msg = f"Sent {len(result.sent)} email(s)."
        if result.failed:
            msg += " Failed: " + "; ".join(f"#{k}: {v}" for k, v in result.failed.items())
        return back("/drafts", msg)

    # -------------------------------------------------------------- settings

    @get("/settings")
    async def settings_page(request: Request):
        c = conn()
        values = {k: db.get_setting(c, k) for k in db.DEFAULT_SETTINGS}
        p = st.profile
        return page(request, "settings.html", values=values, prof=p,
                    template=drafting.template_label(drafting.choose_template(p), p) if p else None,
                    states=sorted(drafting.US_STATE_NAMES))

    @post("/settings")
    async def settings_save(request: Request):
        f = await form(request)
        c = conn()
        try:
            for key in db.DEFAULT_SETTINGS:
                if key in f:
                    val = f[key].strip()
                    if key in ("daily_send_cap", "smtp_port", "broker_recheck_days", "request_followup_days"):
                        if not val.isdigit():
                            raise ValueError(f"{key} must be a whole number")
                    if key == "smtp_security" and val not in ("starttls", "ssl"):
                        raise ValueError("smtp_security must be starttls or ssl")
                    db.set_setting(c, key, val)
        except ValueError as exc:
            return back("/settings", str(exc))
        return back("/settings", "Settings saved.")

    @post("/settings/state")
    async def settings_state(request: Request):
        if st.profile is None or st.passphrase is None:
            return back("/unlock?next=/settings", "Unlock your profile first.")
        f = await form(request)
        st.profile.state = f.get("state", "").strip().upper()
        st.profile.country = f.get("country", "US").strip().upper() or "US"
        profile.save(st.profile, st.passphrase)
        return back("/settings", "Saved to your encrypted profile.")

    # ------------------------------------------------------------ middleware

    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return Response("Forbidden host", status_code=403)
        if request.url.path.startswith("/static/"):
            return await call_next(request)
        q = request.query_params.get("token")
        if q is not None:
            if not secrets.compare_digest(q, st.token):
                return Response("Bad token", status_code=403)
            resp = RedirectResponse(request.url.path or "/", status_code=303)
            resp.set_cookie(COOKIE, st.token, httponly=True, samesite="strict")
            return resp
        cookie = request.cookies.get(COOKIE, "")
        if not secrets.compare_digest(cookie, st.token):
            return Response("Open footprint with the link printed by 'footprint ui'.", status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin is not None and origin != f"http://{request.headers.get('host')}":
                return Response("Cross-origin request refused", status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return Response("Cross-site request refused", status_code=403)
            sent = request.headers.get("x-csrf-token") or request.query_params.get("csrf")
            if sent is None and request.headers.get("content-type", "").startswith(
                "application/x-www-form-urlencoded"
            ):
                # Read the raw body (Starlette replays it to the endpoint); calling
                # request.form() here would leave the endpoint an empty form.
                # Multipart uploads carry the token in the query string instead.
                fields = parse_qs((await request.body()).decode("utf-8", "replace"))
                sent = (fields.get("csrf") or [None])[0]
            if not sent or not secrets.compare_digest(str(sent), st.csrf):
                return Response("Missing or bad CSRF token", status_code=403)
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "frame-ancestors 'none'; form-action 'self' mailto:; base-uri 'none'"
        )
        resp.headers["X-Frame-Options"] = "DENY"
        # "same-origin" (not "no-referrer"): with no-referrer, browsers send
        # "Origin: null" on form posts, which the origin check above must refuse.
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    routes.append(Mount("/static", StaticFiles(directory=str(pkg / "static")), name="static"))
    app = Starlette(routes=routes, middleware=[Middleware(BaseHTTPMiddleware, dispatch=guard)])
    app.state.fp = st
    app.state.port = port
    return app


def serve(db_path: Path | None = None, port: int = 8765, open_browser: bool = True) -> None:
    import threading
    import webbrowser

    import uvicorn

    token = secrets.token_urlsafe(32)
    app = create_app(db_path, token, port)
    url = f"http://127.0.0.1:{port}/?token={token}"
    print(f"footprint UI: {url}\n(only reachable from this computer; Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # Bound to loopback only, deliberately not configurable.
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, server_header=False)

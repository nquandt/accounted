import email
import smtplib

import pytest

from footprint import db, drafting, profile, rank, sender, tracker
from footprint.scan import scan

PROFILE = profile.Profile(
    full_name="Alex Example", emails=["alex@example.org", "alex.example@example.com"], country="US", state="CA",
    smtp_from="alex@example.org", smtp_username="alex@example.org", smtp_password="bridge-pass",
)


@pytest.fixture
def conn(tmp_path, mbox, proton_csv):
    c = db.connect(tmp_path / "t.db")
    scan(c, [mbox], [proton_csv])
    rank.refresh_rankings(c)
    tracker.sync_from_services(c)
    yield c
    c.close()


def item_id(conn, domain):
    return conn.execute("SELECT id FROM items WHERE kind='account' AND key=?", (domain,)).fetchone()[0]


class FakeSMTP:
    instances = []

    def __init__(self, fail_for=None, fail_login=False):
        self.sent, self.logged_in, self.fail_for, self.fail_login = [], None, fail_for, fail_login
        FakeSMTP.instances.append(self)

    def login(self, u, p):
        if self.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad")
        self.logged_in = (u, p)

    def send_message(self, msg):
        if self.fail_for and self.fail_for in msg["To"]:
            raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no")})
        self.sent.append(msg)

    def quit(self):
        pass


def factory(**kw):
    return lambda host, port, security, ctx: FakeSMTP(**kw)


def test_template_choice():
    assert drafting.choose_template(profile.Profile(country="US", state="CA")) == "us-state"
    assert drafting.choose_template(profile.Profile(country="US", state="VA")) == "us-state"
    assert drafting.choose_template(profile.Profile(country="US", state="FL")) == "generic"
    assert drafting.choose_template(profile.Profile(country="DE")) == "gdpr"
    assert drafting.choose_template(profile.Profile(country="JP")) == "generic"


@pytest.mark.parametrize("state,law,days", [("CA", "California Consumer Privacy Act", 45),
                                            ("CO", "Colorado Privacy Act", 45), ("IA", "Iowa", 90)])
def test_render_state_variants(state, law, days):
    p = profile.Profile(full_name="Alex Example", country="US", state=state)
    r = drafting.render("auto", p, "Tiny App", "alex@example.org", "alexx")
    assert law in r.body and f"within {days} days" in r.body
    assert "alex@example.org" in r.body and "alexx" in r.body and r.body.rstrip().endswith("Alex Example")
    assert "if that law does not apply" in r.body.lower()


def test_render_generic_and_gdpr_and_needs_name():
    g = drafting.render("generic", PROFILE, "X", "a@example.org")
    assert "Privacy Act" not in g.body and "GDPR" not in g.body
    e = drafting.render("gdpr", PROFILE, "X", "a@example.org")
    assert "Article 17" in e.body and "one month" in e.body
    with pytest.raises(ValueError):
        drafting.render("auto", profile.Profile(), "X", "a@example.org")


def test_eligible_and_create_draft(conn, tmp_path):
    eligible = {r["key"] for r in drafting.eligible_items(conn)}
    assert "tinyrecipe-example-app.com" in eligible       # not in JustDeleteMe
    assert "dropbox.com" not in eligible                  # easy self-serve delete
    d_id = drafting.create_draft(conn, item_id(conn, "tinyrecipe-example-app.com"))
    d = drafting.get_draft(conn, d_id)
    assert d["account_email"] == "alex.example@example.com" and d["to_addr"] == ""
    assert "tinyrecipe-example-app.com" not in {r["key"] for r in drafting.eligible_items(conn)}

    path = drafting.write_eml(d, PROFILE, tmp_path)
    msg = email.message_from_bytes(path.read_bytes())
    assert msg["X-Unsent"] == "1" and msg["Subject"] == drafting.SUBJECT
    assert "Alex Example" in msg.get_payload(decode=True).decode()
    assert drafting.mailto_link(drafting.render_draft(d, PROFILE)).startswith("mailto:?subject=")


def test_draft_body_never_stored(tmp_path, mbox):
    path = tmp_path / "leak.db"
    c = db.connect(path)
    scan(c, [mbox], [])
    rank.refresh_rankings(c)
    tracker.sync_from_services(c)
    d = drafting.create_draft(c, item_id(c, "spotify.com"), to_addr="privacy@spotify.com")
    drafting.render_draft(drafting.get_draft(c, d), PROFILE)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    assert b"Alex Example" not in path.read_bytes()


def make_drafts(conn, n):
    ids = []
    for dom in ["spotify.com", "adobe.com", "etsy.com", "canva.com", "notion.so", "reddit.com"][:n]:
        ids.append(drafting.create_draft(conn, item_id(conn, dom), to_addr=f"privacy@{dom}"))
    return ids


def test_send_requires_approval_and_respects_cap(conn):
    db.set_setting(conn, "daily_send_cap", "3")
    ids = make_drafts(conn, 5)
    with pytest.raises(sender.SendError, match="only 3 more"):
        sender.approve_batch(conn, ids, "test")
    # nothing approved, nothing sent
    assert all(drafting.get_draft(conn, i)["status"] == "draft" for i in ids)

    batch = sender.approve_batch(conn, ids[:3], "test")
    FakeSMTP.instances.clear()
    res = sender.send_batch(conn, batch, PROFILE, smtp_factory=factory())
    assert sorted(res.sent) == ids[:3] and not res.failed
    smtp = FakeSMTP.instances[0]
    assert smtp.logged_in == ("alex@example.org", "bridge-pass")
    assert [m["To"] for m in smtp.sent] == ["privacy@spotify.com", "privacy@adobe.com", "privacy@etsy.com"]
    assert smtp.sent[0]["From"] == "alex@example.org" and smtp.sent[0]["X-Unsent"] is None
    assert "California Consumer Privacy Act" in smtp.sent[0].get_content()

    item = tracker.get_item(conn, item_id(conn, "spotify.com"))
    assert item["status"] == "requested" and item["due_on"]
    assert sender.remaining_today(conn) == 0
    with pytest.raises(sender.SendError):
        sender.approve_batch(conn, ids[3:4], "test")


def test_send_checks(conn):
    ids = make_drafts(conn, 2)
    no_to = drafting.create_draft(conn, item_id(conn, "tinyrecipe-example-app.com"))
    with pytest.raises(sender.SendError, match="no recipient"):
        sender.approve_batch(conn, [no_to], "test")
    with pytest.raises(sender.SendError, match="smtp"):
        b = sender.approve_batch(conn, ids[:1], "test")
        sender.send_batch(conn, b, profile.Profile(full_name="A"), smtp_factory=factory())


def test_failed_login_unapproves(conn):
    ids = make_drafts(conn, 2)
    b = sender.approve_batch(conn, ids, "test")
    with pytest.raises(sender.SendError, match="login failed"):
        sender.send_batch(conn, b, PROFILE, smtp_factory=factory(fail_login=True))
    assert all(drafting.get_draft(conn, i)["status"] == "draft" for i in ids)


def test_one_recipient_refused(conn):
    ids = make_drafts(conn, 2)
    b = sender.approve_batch(conn, ids, "test")
    res = sender.send_batch(conn, b, PROFILE, smtp_factory=factory(fail_for="adobe"))
    assert res.sent == [ids[0]] and ids[1] in res.failed
    assert drafting.get_draft(conn, ids[1])["status"] == "failed"


def test_tls_context_loopback_only_unverified():
    import ssl
    assert sender.tls_context("127.0.0.1", "").verify_mode == ssl.CERT_NONE
    assert sender.tls_context("smtp.example.net", "").verify_mode == ssl.CERT_REQUIRED

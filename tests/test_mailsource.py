import io
import zipfile

from footprint.mailsource import iter_inputs, iter_mbox_stream, parse_date


def test_reads_every_message_headers_only(mbox):
    msgs = list(iter_inputs([mbox]))
    assert len(msgs) == 39
    # "From the team" inside a body must not start a new message.
    notion = [m for m in msgs if m.from_addr == "team@makenotion.com"]
    assert len(notion) == 1 and notion[0].subject == "Welcome to Notion"


def test_decodes_encoded_subject(mbox):
    subjects = {m.subject for m in iter_inputs([mbox])}
    assert "Welcome to Duolingo! 🦉" in subjects


def test_garbage_date_is_none(mbox):
    strava = [m for m in iter_inputs([mbox]) if m.from_addr == "no-reply@strava.com"]
    assert strava[0].date is None
    assert parse_date("Mon, 01 Jan 1900 00:00:00 +0000") is None


def test_large_body_skipped_and_next_message_parsed(mbox):
    msgs = list(iter_inputs([mbox]))
    canva = [m for m in msgs if m.from_addr == "invoice@canva.com"]
    assert canva and canva[0].subject == "Your Canva Pro invoice"
    # the message after the big one is still found
    assert any(m.from_addr == "no-reply@strava.com" for m in msgs)


def test_list_unsubscribe_marks_bulk(mbox):
    medium = [m for m in iter_inputs([mbox]) if m.from_addr == "noreply@medium.com"]
    assert medium and all(m.bulk and m.has_list_unsubscribe for m in medium)


def test_crlf_and_thunderbird_from_line():
    raw = (
        b"From - Sat Jan 03 12:00:00 2015\r\n"
        b"From: Shop <orders@shop.example.net>\r\nSubject: Your order\r\n"
        b"Date: Sat, 03 Jan 2015 12:00:00 +0000\r\n\r\nbody\r\n\r\n"
        b"From - Sun Jan 04 12:00:00 2015\r\n"
        b"From: B <b@b.example.net>\r\nSubject: second\r\n\r\nbody\r\n"
    )
    msgs = list(iter_mbox_stream(io.BytesIO(raw), "t"))
    assert [m.subject for m in msgs] == ["Your order", "second"]
    assert msgs[0].date.year == 2015


def test_eml_directory_and_zip(tmp_path, mbox):
    eml_dir = tmp_path / "proton-export"
    eml_dir.mkdir()
    (eml_dir / "1.eml").write_bytes(b"From: X <hi@x.example.net>\nSubject: Welcome to X\n\nbody\n")
    (eml_dir / "1.metadata.json").write_text("{}")
    msgs = list(iter_inputs([eml_dir]))
    assert [m.subject for m in msgs] == ["Welcome to X"]

    zpath = tmp_path / "takeout.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(mbox, "Takeout/Mail/All mail Including Spam and Trash.mbox")
        zf.writestr("Takeout/archive_browser.html", "<html></html>")
    assert len(list(iter_inputs([zpath]))) == 39

from footprint import detect
from footprint.domains import registrable, service_domain


def test_registrable():
    assert registrable("no-reply@mail.example.co.uk") == "example.co.uk"
    assert registrable("https://www.dropbox.com/login?x=1") == "dropbox.com"
    assert registrable("accounts.google.com") == "google.com"
    assert registrable("localhost") is None
    assert registrable("") is None


def test_sender_aliases():
    assert service_domain("noreply@redditmail.com") == "reddit.com"
    assert service_domain("no-reply@dropboxmail.com") == "dropbox.com"


def test_classify():
    assert detect.SIGNUP in detect.classify("Welcome to Foo!", False)
    assert detect.SIGNUP in detect.classify("Please verify your email address", False)
    assert detect.SIGNUP in detect.classify("Confirm your MySpace account", False)
    assert detect.SIGNUP in detect.classify("Verify your Reddit email address", False)
    assert detect.SIGNUP in detect.classify("Activate your Acme account", False)
    assert detect.RESET in detect.classify("Reset your password", False)
    assert detect.SECURITY in detect.classify("New sign-in to your account", False)
    assert detect.RECEIPT in detect.classify("Your receipt from Foo", False)
    assert detect.RECEIPT in detect.classify("Your Etsy Purchase from Shop (123)", False)
    assert detect.TERMS in detect.classify("Updates to our Terms of Service", False)
    assert detect.DELETED in detect.classify("Your account has been deleted", False)
    assert detect.classify("Lunch on Friday?", False) == set()
    assert detect.classify("This week's stories", True) == {detect.NEWSLETTER}


def test_looks_automated():
    assert detect.looks_automated("no-reply@x.com")
    assert detect.looks_automated("notifications+abc@x.com")
    assert not detect.looks_automated("jordan@x.com")

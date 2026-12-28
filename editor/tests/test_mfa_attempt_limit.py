"""One limit covers every page that takes an MFA code.

The /mfa page and the /setup-mfa page check codes through the same helper, so
they share one set of counters. Setup is for a user with no second factor yet:
one who has it is sent on, and the setup page checks nothing for them.
"""
import re
import secrets
from pathlib import Path

import pyotp
import pytest
from fastapi.testclient import TestClient

import auth
import login_throttle

IP = "198.51.100.1"


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(login_throttle, "throttle", login_throttle.LoginThrottle(
        window=900, lockout=900, limit_ip=30, limit_account_ip=5, limit_account=50, clock=c))
    return c


@pytest.fixture
def client(monkeypatch):
    import main
    from routers import local_auth
    monkeypatch.setattr(local_auth, "_request_ip",
                        lambda request: request.headers.get("x-test-ip", IP))
    return TestClient(main.app, headers={"Origin": "http://testserver"})


def _mk_user(*, enrolled):
    from config_db import MfaCredential, Tenant, UserAccount, crypto, get_db_session
    db = next(get_db_session())
    oid, uid = secrets.token_hex(8), secrets.token_hex(8)
    slug = f"lim-{oid[:6]}"
    db.add(Tenant(id=oid, name=slug, slug=slug, display_name=slug,
                  lifecycle_status="active", is_active=True))
    db.commit()
    db.add(UserAccount(id=uid, org_id=oid, username="eve", full_username=f"eve@{slug}.test",
                       role="user", is_active=True, auth_method="local"))
    db.commit()
    secret = pyotp.random_base32()
    db.add(MfaCredential(user_id=uid, totp_secret_enc=crypto.encrypt(secret),
                         is_enabled=enrolled))
    db.commit()
    session = auth.make_session_token(db.get(UserAccount, uid))
    db.close()
    return {"uid": uid, "secret": secret,
            "pending": {"elefant_mfa_pending": auth.make_mfa_pending_token(uid)},
            "session": {"elefant_session": session}}


@pytest.fixture
def new_user(client):
    return _mk_user(enrolled=False)


@pytest.fixture
def enrolled(client):
    return _mk_user(enrolled=True)


def _post(client, path, code, cookies, ip=IP):
    client.cookies.clear()
    return client.post(path, data={"code": code, "next": "/"}, cookies=cookies,
                       headers={"x-test-ip": ip}, follow_redirects=False)


def _now(u):
    return pyotp.TOTP(u["secret"]).now()


def _wrong(u):
    totp = pyotp.TOTP(u["secret"])
    return next(c for c in ("000000", "111111", "222222", "333333")
                if not totp.verify(c, valid_window=1))


def _is_enabled(uid):
    from config_db import MfaCredential, get_db_session
    db = next(get_db_session())
    try:
        return db.query(MfaCredential).filter_by(user_id=uid).first().is_enabled
    finally:
        db.close()


def test_setup_stops_after_five_wrong_codes_and_opens_again(client, clock, new_user):
    for _ in range(5):
        r = _post(client, "/setup-mfa", _wrong(new_user), new_user["pending"])
        assert r.status_code == 401
        assert "Invalid 6-digit code" in r.text
    # Locked: the right code is refused as well, and nothing is enrolled.
    r = _post(client, "/setup-mfa", _now(new_user), new_user["pending"])
    assert r.status_code == 429
    assert "Too many attempts. Try again in 15 minutes." in r.text
    assert int(r.headers["retry-after"]) == 900
    assert "elefant_session" not in r.cookies
    assert not _is_enabled(new_user["uid"])
    # Trying again while locked does not make the wait longer.
    clock.t += 901
    r = _post(client, "/setup-mfa", _now(new_user), new_user["pending"])
    assert r.status_code == 302
    assert "elefant_session" in r.cookies
    assert _is_enabled(new_user["uid"])


def test_setup_from_the_profile_page_has_the_same_limit(client, new_user):
    for _ in range(5):
        assert _post(client, "/setup-mfa", _wrong(new_user), new_user["session"]).status_code == 401
    assert _post(client, "/setup-mfa", _now(new_user), new_user["session"]).status_code == 429


def test_the_two_pages_share_one_count(client, new_user):
    for _ in range(5):
        assert _post(client, "/setup-mfa", _wrong(new_user), new_user["pending"]).status_code == 401
    assert _post(client, "/mfa", _now(new_user), new_user["pending"]).status_code == 429


def test_another_address_is_not_locked_out(client, new_user):
    for _ in range(5):
        _post(client, "/setup-mfa", _wrong(new_user), new_user["pending"])
    r = _post(client, "/setup-mfa", _now(new_user), new_user["pending"], ip="203.0.113.9")
    assert r.status_code == 302 and "elefant_session" in r.cookies


@pytest.mark.parametrize("code", [_now, _wrong], ids=["right", "wrong"])
def test_setup_checks_no_code_for_an_enrolled_user(client, enrolled, code):
    """The answer is the same whatever the code, and no session comes of it."""
    r = _post(client, "/setup-mfa", code(enrolled), enrolled["pending"])
    assert r.status_code == 302
    assert r.headers["location"] == "/mfa?next=%2F"
    assert "elefant_session" not in r.cookies
    # Already signed in: back to where they came from.
    r = _post(client, "/setup-mfa", code(enrolled), enrolled["session"])
    assert r.status_code == 302 and r.headers["location"] == "/"
    # The sign-in page still takes the code.
    r = _post(client, "/mfa", _now(enrolled), enrolled["pending"])
    assert r.status_code == 302 and "elefant_session" in r.cookies


def test_codes_are_checked_in_one_place():
    """A page that calls verify_totp itself would have no limit."""
    editor = Path(__file__).resolve().parents[1]
    calls = [f"{p.relative_to(editor)}: {line.strip()}"
             for p in sorted(editor.rglob("*.py")) if "tests" not in p.parts
             for line in p.read_text().splitlines()
             if re.search(r"\bverify_totp\(", line) and not line.startswith("def ")]
    assert len(calls) == 1 and calls[0].startswith("routers/local_auth.py"), calls

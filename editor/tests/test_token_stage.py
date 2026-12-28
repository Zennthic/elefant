"""Each sign-in token works only at the stage it was issued for.

The session cookie and the mid-login cookie are both JWTs signed with
SESSION_SECRET, told apart by their `stage` claim. Each decoder takes its own
stage and refuses every other, so a stage added later is refused by default.
"""
import secrets
import time

import jwt
import pyotp
import pytest
from fastapi.testclient import TestClient

import auth

PASSWORD = "correct horse battery"


@pytest.fixture
def client():
    import main
    return TestClient(main.app, headers={"Origin": "http://testserver"})


@pytest.fixture
def enrolled(client):
    """A user with a password and an enabled second factor."""
    from config_db import MfaCredential, Tenant, UserAccount, crypto, get_db_session
    db = next(get_db_session())
    oid, uid = secrets.token_hex(8), secrets.token_hex(8)
    slug = f"stg-{oid[:6]}"
    db.add(Tenant(id=oid, name=slug, slug=slug, display_name=slug,
                  domain=f"{slug}.test", lifecycle_status="active", is_active=True))
    db.commit()
    login = f"dana@{slug}.test"
    db.add(UserAccount(id=uid, org_id=oid, username="dana", full_username=login,
                       role="user", is_active=True, auth_method="local",
                       password_hash=auth.hash_password(PASSWORD)))
    db.commit()
    secret = pyotp.random_base32()
    db.add(MfaCredential(user_id=uid, totp_secret_enc=crypto.encrypt(secret),
                         is_enabled=True))
    db.commit()
    db.close()
    return {"uid": uid, "login": login, "secret": secret}


def _sign(**claims):
    return jwt.encode({"exp": int(time.time()) + 600, **claims},
                      auth.SESSION_SECRET, algorithm="HS256")


def _session_token(uid):
    from config_db import UserAccount, get_db_session
    db = next(get_db_session())
    try:
        return auth.make_session_token(db.get(UserAccount, uid))
    finally:
        db.close()


# ── the decoders ─────────────────────────────────────────────────────────────

def test_the_session_decoder_refuses_a_mid_login_token(enrolled):
    token = auth.make_mfa_pending_token(enrolled["uid"])
    assert auth.decode_mfa_pending_token(token) == enrolled["uid"]
    assert auth.decode_session_token(token) is None


def test_the_mid_login_decoder_refuses_a_session_token(enrolled):
    token = _session_token(enrolled["uid"])
    assert auth.decode_session_token(token)["uid"] == enrolled["uid"]
    assert auth.decode_mfa_pending_token(token) is None


@pytest.mark.parametrize("stage", ["mfa", "reset", "", None, 0, ["session"]])
def test_the_session_decoder_refuses_every_other_stage(stage):
    assert auth.decode_session_token(_sign(uid="u1", sepoch=0, stage=stage)) is None


def test_a_session_issued_before_the_claim_existed_still_works(enrolled):
    """An upgrade signs nobody out: those cookies carry no stage at all."""
    claims = auth.decode_session_token(_sign(uid=enrolled["uid"], role="user"))
    assert claims["uid"] == enrolled["uid"]


# ── the sign-in flow ─────────────────────────────────────────────────────────

def test_only_the_finished_sign_in_opens_a_session(client, enrolled):
    r = client.post("/login", data={"username": enrolled["login"],
                                    "password": PASSWORD, "next": "/"},
                    follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/mfa")
    pending = r.cookies["elefant_mfa_pending"]
    assert "elefant_session" not in r.cookies

    # Each way a handler reads the session: the nginx gate, a handler that
    # decodes the cookie itself, a role guard, and the sign-in pages.
    client.cookies.clear()
    as_session = {"elefant_session": pending}
    assert client.get("/api/auth/check", cookies=as_session).status_code == 401
    assert client.get("/api/me", cookies=as_session).status_code == 401
    assert client.get("/api/admin/whoami",
                      cookies=as_session).json() == {"authenticated": False}
    r = client.get("/change-password", cookies=as_session, follow_redirects=False)
    assert r.status_code in (302, 307) and "/login" in r.headers["location"]
    r = client.get("/setup-mfa", cookies=as_session, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"

    # The code finishes the sign-in, and the session it issues is accepted.
    client.cookies.clear()
    r = client.post("/mfa", data={"code": pyotp.TOTP(enrolled["secret"]).now(), "next": "/"},
                    cookies={"elefant_mfa_pending": pending}, follow_redirects=False)
    assert r.status_code == 302
    session = r.cookies["elefant_session"]
    client.cookies.clear()
    r = client.get("/api/auth/check", cookies={"elefant_session": session})
    assert r.status_code == 200
    assert r.headers["X-Auth-User-Id"] == enrolled["uid"]

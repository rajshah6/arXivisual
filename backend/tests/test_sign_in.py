"""Sign-in and the per-account quota on POST /api/process (in-memory SQLite,
no network: Google's key endpoint is replaced by a key generated here).

Background: every per-client limit used to be keyed on an IP address, which is
not a person — the daily cap filled with one paper each from a thousand
addresses. The per-person limit now hangs on a signed-in account. These tests
pin (1) that only a credential Google really signed for OUR client becomes an
account, (2) that a session token is ours alone to mint, and (3) that the
quota is per account, durable, and not beatable by parallel submissions.
"""

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import api.auth as auth
import api.routes as routes_module
import api.throttle as throttle
import api.turnstile as turnstile
from api.routes import router
from db import queries
from db.connection import get_db
from db.models import Base, JobOwner, ProcessingJob, User

CLIENT_ID = "1234-test.apps.googleusercontent.com"
SESSION_SECRET = "test-session-secret-" + "x" * 32
KID = "google-key-1"
PAPERS = ["1706.03762", "1810.04805", "1512.03385", "2010.11929", "1409.1556", "1312.6114", "1406.2661"]


@pytest.fixture(scope="module")
def google_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks(private_key, kid=KID) -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    return {"keys": [{**jwk, "kid": kid, "alg": "RS256", "use": "sig"}]}


def google_token(key, *, kid=KID, **claims) -> str:
    """An ID token shaped like Google's. A claim passed as None is left out."""
    now = int(time.time())
    payload = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "110000000000000000001",
        "email": "Ada@Example.edu",
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
        **claims,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid})


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db, monkeypatch, google_key):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(routes_module, "process_paper_job", _noop)
    monkeypatch.delenv("USE_TEMPORAL", raising=False)
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    monkeypatch.delenv("REQUIRE_SIGN_IN", raising=False)
    monkeypatch.delenv("RATE_LIMIT_PROCESS_PER_USER_DAILY", raising=False)
    monkeypatch.delenv("AUTH_SESSION_DAYS", raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("AUTH_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "100")
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "0")
    for lim in (throttle.per_ip_limiter, throttle.per_ip_daily_limiter, throttle.sign_in_limiter):
        lim.reset()
    monkeypatch.setattr(throttle.per_ip_limiter, "max_events", 100)
    monkeypatch.setattr(throttle.per_ip_daily_limiter, "max_events", 100)
    monkeypatch.setattr(throttle.sign_in_limiter, "max_events", 100)

    # Google's key endpoint, counted so tests can assert how often we ask.
    auth.reset_google_keys()
    fetches: list[int] = []

    async def fake_fetch():
        fetches.append(1)
        return _jwks(google_key)

    monkeypatch.setattr(auth, "_fetch_google_jwks", fake_fetch)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        c.jwks_fetches = fetches
        yield c
    auth.reset_google_keys()


async def _sign_in(client, key, **claims) -> dict:
    """Sign in and return the Authorization header for that session."""
    resp = await client.post("/api/auth/google", json={"credential": google_token(key, **claims)})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def _submit(client, arxiv_id, headers=None, **body):
    return client.post("/api/process", json={"arxiv_id": arxiv_id, **body}, headers=headers or {})


async def _only_user(db) -> User:
    return (await db.execute(select(User))).scalar_one()


async def _count(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def _owned_job(db, user_id, *, age=timedelta(0), status="completed", error=None) -> str:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    db.add(ProcessingJob(id=job_id, status=status, error=error,
                         created_at=queries._utcnow_naive() - age))
    await db.flush()
    db.add(JobOwner(job_id=job_id, user_id=user_id))
    await db.commit()
    return job_id


# --- a Google credential becomes an account ---------------------------------

async def test_sign_in_creates_an_account_and_a_session(client, db, google_key):
    resp = await client.post("/api/auth/google", json={"credential": google_token(google_key)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["account"] == {
        "email": "ada@example.edu", "unlimited": False, "daily_limit": 3, "used": 0, "remaining": 3,
        "next_available_in": None,
    }
    user = await _only_user(db)
    assert (user.provider, user.subject, user.email) == ("google", "110000000000000000001", "ada@example.edu")
    assert auth.read_session_token(body["token"]) == user.id
    # ~30 days, as naive UTC like every other datetime the API returns.
    expires = datetime.fromisoformat(body["expires_at"])
    assert expires.tzinfo is None
    assert timedelta(days=29) < expires - queries._utcnow_naive() < timedelta(days=31)


async def test_the_account_is_the_google_subject_not_the_email(client, db, google_key):
    # Same person, renamed address: one account. Same address on a different
    # Google account: a different one.
    await _sign_in(client, google_key)
    await _sign_in(client, google_key, email="ada.lovelace@example.edu")
    user = await _only_user(db)
    assert user.email == "ada.lovelace@example.edu"
    await _sign_in(client, google_key, sub="110000000000000000002", email="ada.lovelace@example.edu")
    assert await _count(db, User) == 2


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "someone-elses-app.apps.googleusercontent.com"},  # minted for another site
        {"iss": "https://accounts.example.com"},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"email_verified": False},
        {"email_verified": None},
        {"email": None},
        {"sub": None},
        {"exp": None},
    ],
    ids=["audience", "issuer", "expired", "unverified", "no-verified-claim", "no-email", "no-sub", "no-exp"],
)
async def test_credentials_google_did_not_mint_for_us_are_refused(client, db, google_key, claims):
    resp = await client.post("/api/auth/google", json={"credential": google_token(google_key, **claims)})
    assert resp.status_code == 401
    assert await _count(db, User) == 0


async def test_a_token_signed_by_another_key_is_refused(client, db, other_key):
    # Right key id, wrong key: the signature is what counts.
    resp = await client.post("/api/auth/google", json={"credential": google_token(other_key)})
    assert resp.status_code == 401
    assert await _count(db, User) == 0


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


async def test_the_token_does_not_choose_its_own_algorithm(client, db, google_key):
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1", "email": "m@x.io",
              "email_verified": True, "iat": now, "exp": now + 3600}
    body = _b64(json.dumps(claims).encode())
    # Algorithm confusion: HS256 "signed" with the PUBLIC key, which anyone has.
    public_pem = google_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode())
    sig = _b64(hmac.new(public_pem, f"{head}.{body}".encode(), hashlib.sha256).digest())
    forged_hs256 = f"{head}.{body}.{sig}"
    # And the unsigned token.
    head_none = _b64(json.dumps({"alg": "none", "typ": "JWT", "kid": KID}).encode())
    forged_none = f"{head_none}.{body}."
    for forged in (forged_hs256, forged_none, "not-a-jwt"):
        resp = await client.post("/api/auth/google", json={"credential": forged})
        assert resp.status_code == 401
    assert await _count(db, User) == 0


async def test_unknown_key_ids_cannot_make_us_hammer_google(client, google_key, other_key):
    # An unknown key id may mean "rotated" — or a forgery. One look, then not
    # again for a minute however many arrive.
    for _ in range(3):
        resp = await client.post(
            "/api/auth/google", json={"credential": google_token(other_key, kid="made-up")},
        )
        assert resp.status_code == 401
    assert len(client.jwks_fetches) == 1
    # A real credential still verifies from the cached keys.
    await _sign_in(client, google_key)
    assert len(client.jwks_fetches) == 1


async def test_sign_in_says_unavailable_when_googles_keys_cannot_be_fetched(client, db, google_key, monkeypatch):
    async def boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(auth, "_fetch_google_jwks", boom)
    resp = await client.post("/api/auth/google", json={"credential": google_token(google_key)})
    assert resp.status_code == 503 and resp.headers["Retry-After"] == "60"
    assert await _count(db, User) == 0


async def test_cached_keys_keep_working_when_a_refresh_fails(client, google_key, monkeypatch):
    await _sign_in(client, google_key)  # fills the cache

    async def boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(auth, "_fetch_google_jwks", boom)
    monkeypatch.setattr(auth, "_google_keys_expire_at", 0.0)  # cache is now stale
    monkeypatch.setattr(auth, "_google_keys_last_attempt", float("-inf"))
    await _sign_in(client, google_key)


async def test_sign_in_is_inert_until_configured(client, google_key, monkeypatch):
    cred = {"credential": google_token(google_key)}
    assert (await client.get("/api/auth/config")).json() == {
        "google_client_id": CLIENT_ID, "sign_in_required": False, "daily_limit": 3,
    }
    # A secret too short to be a signing key counts as no secret.
    monkeypatch.setenv("AUTH_SESSION_SECRET", "short")
    assert (await client.post("/api/auth/google", json=cred)).status_code == 404
    assert (await client.get("/api/auth/config")).json()["google_client_id"] is None
    monkeypatch.setenv("AUTH_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.delenv("GOOGLE_CLIENT_ID")
    assert (await client.post("/api/auth/google", json=cred)).status_code == 404
    # ...and the anonymous start path is exactly what it was.
    assert (await _submit(client, PAPERS[0])).status_code == 200


async def test_sign_in_attempts_are_rate_limited_per_address(client, google_key, monkeypatch):
    monkeypatch.setattr(throttle.sign_in_limiter, "max_events", 2)
    cred = {"credential": google_token(google_key)}
    codes = [(await client.post("/api/auth/google", json=cred)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# --- a session is ours alone to mint ----------------------------------------

async def test_me_needs_a_live_session_of_ours(client, db, google_key, monkeypatch):
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    assert (await client.get("/api/me", headers=headers)).status_code == 200

    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    expired, _ = auth.issue_session_token(user.id, now=datetime.now(UTC) - timedelta(days=31))
    wrong_secret = jwt.encode(
        {"sub": user.id, "aud": auth.SESSION_AUDIENCE, "exp": int(time.time()) + 600},
        "another-secret-" + "y" * 32, algorithm="HS256",
    )
    wrong_audience = jwt.encode(
        {"sub": user.id, "aud": "some-other-service", "exp": int(time.time()) + 600},
        SESSION_SECRET, algorithm="HS256",
    )
    never_expires = jwt.encode(
        {"sub": user.id, "aud": auth.SESSION_AUDIENCE}, SESSION_SECRET, algorithm="HS256",
    )
    for bad in (
        {},
        bearer("garbage"),
        bearer(expired),
        bearer(wrong_secret),
        bearer(wrong_audience),
        bearer(never_expires),
        bearer(google_token(google_key)),  # Google's credential is not our session
        {"Authorization": headers["Authorization"].replace("Bearer ", "Basic ")},
    ):
        assert (await client.get("/api/me", headers=bad)).status_code == 401

    # Rotating the secret signs everyone out.
    monkeypatch.setenv("AUTH_SESSION_SECRET", "rotated-secret-" + "z" * 32)
    assert (await client.get("/api/me", headers=headers)).status_code == 401


async def test_a_session_for_an_account_that_no_longer_exists_is_anonymous(client, db, google_key):
    headers = await _sign_in(client, google_key)
    await db.delete(await _only_user(db))
    await db.commit()
    assert (await client.get("/api/me", headers=headers)).status_code == 401


# --- starting a paper: optional, then required ------------------------------

async def test_anonymous_starts_still_work_while_sign_in_is_optional(client, db):
    assert (await _submit(client, PAPERS[0])).status_code == 200
    assert await _count(db, JobOwner) == 0


async def test_required_sign_in_refuses_anonymous_and_dead_sessions(client, db, monkeypatch):
    monkeypatch.setenv("REQUIRE_SIGN_IN", "1")
    anonymous = await _submit(client, PAPERS[0])
    assert anonymous.status_code == 401 and "Sign in" in anonymous.json()["detail"]
    dead = await _submit(client, PAPERS[0], headers={"Authorization": "Bearer garbage"})
    assert dead.status_code == 401
    assert await _count(db, ProcessingJob) == 0
    assert (await client.get("/api/auth/config")).json()["sign_in_required"] is True


async def test_required_but_unconfigured_fails_closed(client, db, google_key, monkeypatch):
    # The alternative to refusing would be an endpoint with no per-person limit.
    headers = await _sign_in(client, google_key)
    monkeypatch.setenv("REQUIRE_SIGN_IN", "1")
    monkeypatch.delenv("AUTH_SESSION_SECRET")
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 401
    assert (await _submit(client, PAPERS[0])).status_code == 401
    assert await _count(db, ProcessingJob) == 0


async def test_a_signed_in_start_records_its_owner(client, db, google_key, monkeypatch):
    monkeypatch.setenv("REQUIRE_SIGN_IN", "1")
    headers = await _sign_in(client, google_key)
    resp = await _submit(client, PAPERS[0], headers=headers)
    assert resp.status_code == 200
    owner = (await db.execute(select(JobOwner))).scalar_one()
    assert (owner.job_id, owner.user_id) == (resp.json()["job_id"], (await _only_user(db)).id)


async def test_a_paper_already_in_flight_needs_no_session(client, google_key, monkeypatch):
    # Returning an existing job starts nothing and costs nothing.
    monkeypatch.setenv("REQUIRE_SIGN_IN", "1")
    headers = await _sign_in(client, google_key)
    first = await _submit(client, PAPERS[0], headers=headers)
    again = await _submit(client, PAPERS[0])
    assert again.status_code == 200 and again.json()["job_id"] == first.json()["job_id"]


# --- the per-account quota --------------------------------------------------

async def test_three_new_papers_a_day_per_account(client, db, google_key):
    ada = await _sign_in(client, google_key)
    codes = [(await _submit(client, p, headers=ada)).status_code for p in PAPERS[:3]]
    assert codes == [200, 200, 200]
    fourth = await _submit(client, PAPERS[3], headers=ada)
    assert fourth.status_code == 429
    assert "limit per account" in fourth.json()["detail"] and "about 24 hours" in fourth.json()["detail"]
    assert 86000 < int(fourth.headers["Retry-After"]) <= 86401
    me = (await client.get("/api/me", headers=ada)).json()
    assert (me["used"], me["remaining"]) == (3, 0)
    assert 86000 < me["next_available_in"] <= 86401  # the page says when, not just "no"

    # Someone else — same address, same minute — has their own three.
    grace = await _sign_in(client, google_key, sub="110000000000000000002", email="grace@example.edu")
    assert (await _submit(client, PAPERS[3], headers=grace)).status_code == 200
    assert await _count(db, ProcessingJob) == 4


async def test_the_window_is_a_rolling_24_hours(client, db, google_key):
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    for _ in range(3):
        await _owned_job(db, user.id, age=timedelta(hours=25))
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 200

    # Two more inside the window: full. The oldest of the three is 23 h old,
    # so the next slot is about an hour away, not at midnight.
    await _owned_job(db, user.id, age=timedelta(hours=23))
    await _owned_job(db, user.id, age=timedelta(hours=2))
    full = await _submit(client, PAPERS[1], headers=headers)
    assert full.status_code == 429 and "about an hour" in full.json()["detail"]
    assert 3500 < int(full.headers["Retry-After"]) <= 3601


async def test_runs_that_never_started_do_not_cost_a_slot(client, db, google_key):
    # A Temporal outage (503) or a lost duplicate race spent nothing; a run
    # that failed after starting did.
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    await _owned_job(db, user.id, status="failed", error=queries.JOB_NOT_STARTED_ERROR)
    await _owned_job(db, user.id, status="failed", error=queries.JOB_DUPLICATE_ERROR)
    await _owned_job(db, user.id, status="failed", error="Render failed")
    await _owned_job(db, user.id, status="completed")
    assert (await client.get("/api/me", headers=headers)).json()["used"] == 2
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 200
    assert (await _submit(client, PAPERS[1], headers=headers)).status_code == 429


async def test_an_account_over_quota_keeps_its_turnstile_token_and_ip_budget(client, db, google_key, monkeypatch):
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    for _ in range(3):
        await _owned_job(db, user.id)
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test-secret")
    verified: list[str] = []

    async def fake_verify(token, remote_ip=None, *, expected_cdata=None):
        verified.append(token)
        return turnstile.TurnstileVerdict(True)

    monkeypatch.setattr(routes_module, "verify_turnstile_detailed", fake_verify)
    xff = {"X-Forwarded-For": "203.0.113.40"}
    resp = await _submit(client, PAPERS[0], headers={**headers, **xff}, turnstile_token="single-use")
    assert resp.status_code == 429
    assert verified == []
    assert "203.0.113.40" not in throttle.per_ip_daily_limiter._events


async def test_parallel_submissions_cannot_overshoot_the_quota(client, db, google_key, monkeypatch):
    # Ten requests fired together all read "2 of 3 used" before any inserts.
    # Simulated by blinding the early check; the insert-time recount, taken
    # under the account's row lock, is what holds.
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    for _ in range(3):
        await _owned_job(db, user.id)
    monkeypatch.setattr(routes_module, "user_quota_verdict", lambda *a, **k: (False, 0))
    xff = {"X-Forwarded-For": "203.0.113.41"}
    resp = await _submit(client, PAPERS[0], headers={**headers, **xff})
    assert resp.status_code == 429 and "limit per account" in resp.json()["detail"]
    assert await _count(db, ProcessingJob) == 3
    # ...and the per-IP slot charged on the way in was handed back.
    assert not throttle.per_ip_daily_limiter._events.get("203.0.113.41")


async def test_create_job_within_quota_is_check_and_insert_in_one(db):
    user = await queries.upsert_user(db, "google", "s1", "a@b.co")
    since = queries._utcnow_naive() - timedelta(hours=24)
    made = [await queries.create_job_within_quota(db, p, user.id, 2, since) for p in PAPERS[:3]]
    assert made[0] and made[1] and made[2] is None
    assert await _count(db, ProcessingJob) == 2 and await _count(db, JobOwner) == 2


async def test_per_user_default_comes_from_the_env_and_zero_disables(client, google_key, monkeypatch):
    headers = await _sign_in(client, google_key)
    monkeypatch.setenv("RATE_LIMIT_PROCESS_PER_USER_DAILY", "1")
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 200
    assert (await _submit(client, PAPERS[1], headers=headers)).status_code == 429
    monkeypatch.setenv("RATE_LIMIT_PROCESS_PER_USER_DAILY", "0")
    assert (await _submit(client, PAPERS[1], headers=headers)).status_code == 200
    me = (await client.get("/api/me", headers=headers)).json()
    assert me["daily_limit"] is None and me["remaining"] is None
    assert (await client.get("/api/auth/config")).json()["daily_limit"] is None


# --- per-account access: custom limit, unlimited, disabled ------------------

async def test_a_custom_daily_limit_replaces_the_default(client, db, google_key):
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    await queries.set_user_access(db, user.id, daily_limit=5)
    codes = [(await _submit(client, p, headers=headers)).status_code for p in PAPERS[:6]]
    assert codes == [200] * 5 + [429]
    # reset = back to the default, which this account is now over.
    await queries.set_user_access(db, user.id, clear_daily_limit=True)
    assert (await client.get("/api/me", headers=headers)).json()["daily_limit"] == 3
    with pytest.raises(ValueError):
        await queries.set_user_access(db, user.id, daily_limit=0)


async def test_an_unlimited_account_skips_the_account_and_ip_limits(client, db, google_key, monkeypatch):
    headers = await _sign_in(client, google_key)
    user = await _only_user(db)
    await queries.set_user_access(db, user.id, unlimited=True)
    # One per address per day would otherwise make "unlimited" mean one.
    monkeypatch.setattr(throttle.per_ip_daily_limiter, "max_events", 1)
    monkeypatch.setattr(throttle.per_ip_limiter, "max_events", 1)
    xff = {"X-Forwarded-For": "203.0.113.42"}
    codes = [(await _submit(client, p, headers={**headers, **xff})).status_code for p in PAPERS[:5]]
    assert codes == [200] * 5
    assert "203.0.113.42" not in throttle.per_ip_daily_limiter._events
    me = (await client.get("/api/me", headers=headers)).json()
    assert me == {"email": "ada@example.edu", "unlimited": True, "daily_limit": None, "used": 5,
                  "remaining": None, "next_available_in": None}
    assert await _count(db, JobOwner) == 5  # still attributed


async def test_an_unlimited_account_is_still_under_the_global_ceilings(client, db, google_key, monkeypatch):
    # Trusted account, untrusted session: a stolen token must not be a blank cheque.
    headers = await _sign_in(client, google_key)
    await queries.set_user_access(db, (await _only_user(db)).id, unlimited=True)
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "2")
    codes = [(await _submit(client, p, headers=headers)).status_code for p in PAPERS[:3]]
    assert codes == [200, 200, 429]
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "0")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test-secret")
    assert (await _submit(client, PAPERS[2], headers=headers)).status_code == 403  # no token


async def test_a_disabled_account_is_refused_everywhere(client, db, google_key):
    headers = await _sign_in(client, google_key)
    await queries.set_user_access(db, (await _only_user(db)).id, disabled=True)
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 403
    assert (await client.get("/api/me", headers=headers)).status_code == 403
    again = await client.post("/api/auth/google", json={"credential": google_token(google_key)})
    assert again.status_code == 403
    assert await _count(db, ProcessingJob) == 0
    await queries.set_user_access(db, (await _only_user(db)).id, disabled=False)
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 200


async def test_access_changes_are_listed_and_found_by_email(client, db, google_key):
    await _sign_in(client, google_key)
    await _sign_in(client, google_key, sub="110000000000000000002", email="grace@example.edu")
    assert await queries.list_users_with_access_changes(db) == []
    (grace,) = await queries.get_users_by_email(db, "  Grace@Example.edu ")
    await queries.set_user_access(db, grace.id, unlimited=True)
    assert [u.email for u in await queries.list_users_with_access_changes(db)] == ["grace@example.edu"]
    assert await queries.set_user_access(db, "usr_missing", unlimited=True) is None


async def test_deleting_an_account_removes_the_person_not_the_papers(client, db, google_key):
    headers = await _sign_in(client, google_key)
    assert (await _submit(client, PAPERS[0], headers=headers)).status_code == 200
    user = await _only_user(db)
    assert await queries.delete_user(db, user.id) is True
    assert (await _count(db, User), await _count(db, JobOwner)) == (0, 0)
    assert await _count(db, ProcessingJob) == 1
    # The old session is dead; signing in again is a new, default account.
    assert (await client.get("/api/me", headers=headers)).status_code == 401
    await _sign_in(client, google_key)
    assert (await _only_user(db)).id != user.id
    assert await queries.delete_user(db, "usr_missing") is False


# --- the arithmetic ---------------------------------------------------------

def test_quota_verdict_says_when_the_next_slot_frees():
    now = datetime(2026, 12, 14, 12, 0, 0)  # naive UTC, the DB convention

    def ago(**kw):
        return now - timedelta(**kw)

    verdict = throttle.user_quota_verdict
    assert verdict(3, [ago(hours=5), ago(hours=1)], now) == (False, 0)
    assert verdict(None, [ago(hours=1)] * 50, now) == (False, 0)
    # At the limit: the oldest must age out.
    assert verdict(3, [ago(hours=20), ago(hours=5), ago(hours=1)], now) == (True, 4 * 3600 + 1)
    # Over it (the limit was lowered): enough must age out to leave limit - 1.
    assert verdict(2, [ago(hours=20), ago(hours=5), ago(hours=1)], now) == (True, 19 * 3600 + 1)


def test_wait_phrase_reads_like_a_person_wrote_it():
    phrase = routes_module._wait_phrase
    assert phrase(86400) == "about 24 hours"
    assert phrase(3 * 3600 + 1200) == "about 3 hours"
    assert phrase(3700) == "about an hour"
    assert phrase(1500) == "about 25 minutes"
    assert phrase(20) == "about 1 minute"

"""Sign-in for starting new papers: a Google identity in, our session token out.

Why accounts at all: every per-client limit on ``POST /api/process`` was keyed
on an IP address, and an address is not a person (see api/throttle.py). The
per-person quota needs an identity that costs something to mint. Watching
papers stays anonymous; only starting a new one asks who you are.

The flow has no redirect, no cookie and no OAuth client secret:

1. The browser's "Sign in with Google" button yields an ID token: a JWT signed
   by Google, minted only for the origins registered on our client ID.
2. ``POST /api/auth/google`` verifies it here (signature against Google's
   published keys, audience = our client ID, issuer, expiry, verified email)
   and answers with a session token: an HS256 JWT under AUTH_SESSION_SECRET.
3. The browser sends that as ``Authorization: Bearer`` on ``/api/process``.

A bearer header rather than a cookie because the API is on another site than
arxivisual.org (``*.azurecontainerapps.io``): a cookie set here would be a
third-party cookie there, which browsers drop. A header is also immune to CSRF.

Configuration (all three inert until set, like Turnstile):

- ``GOOGLE_CLIENT_ID`` — public; the audience every credential must carry.
- ``AUTH_SESSION_SECRET`` — secret, at least 32 characters; signs sessions.
  Rotating it signs everyone out.
- ``REQUIRE_SIGN_IN=1`` — new papers need a session. With it set but sign-in
  not configured, every start is refused (fails CLOSED: the alternative is an
  unmetered endpoint).

Sessions are stateless and live AUTH_SESSION_DAYS (30). There is no revocation
list; ``users.disabled`` is read on every request and is the off switch.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import jwt
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from db import queries
from db.models import User

logger = logging.getLogger(__name__)

PROVIDER_GOOGLE = "google"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
SESSION_AUDIENCE = "arxivisual-api"
_MIN_SECRET_CHARS = 32
# Tolerated clock difference between Google's signer and this container.
_LEEWAY_SECONDS = 30


class InvalidCredential(Exception):
    """The presented Google credential is not one we accept. The message is
    for our logs; callers answer with a fixed sentence."""


class SignInUnavailable(Exception):
    """Sign-in cannot be completed right now for a reason that is ours or
    Google's, not the caller's (keys unreachable, not configured)."""


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str  # Google's stable account id — the identity
    email: str    # verified, lowercased


# --- configuration -----------------------------------------------------------

def google_client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def _session_secret() -> str:
    """The session signing key, or "" when unset or too short to be one. A
    short key is treated as absent rather than used: HS256 under a guessable
    key lets anyone mint a session for any account."""
    secret = os.getenv("AUTH_SESSION_SECRET", "")
    return secret if len(secret) >= _MIN_SECRET_CHARS else ""


def sign_in_configured() -> bool:
    return bool(google_client_id() and _session_secret())


def sign_in_required() -> bool:
    return os.getenv("REQUIRE_SIGN_IN", "").strip().lower() in ("1", "true", "yes")


def session_ttl() -> timedelta:
    try:
        days = int(os.getenv("AUTH_SESSION_DAYS", "30"))
    except ValueError:
        days = 30
    return timedelta(days=max(1, days))


def log_misconfiguration() -> None:
    """Called once at startup: say loudly when the env asks for sign-in that
    cannot work. Nothing is raised — the API still serves every cached paper."""
    if os.getenv("AUTH_SESSION_SECRET") and not _session_secret():
        logger.error(
            "AUTH_SESSION_SECRET is shorter than %d characters and is being ignored",
            _MIN_SECRET_CHARS,
        )
    if sign_in_required() and not sign_in_configured():
        logger.error(
            "REQUIRE_SIGN_IN is set but sign-in is not configured (GOOGLE_CLIENT_ID and "
            "AUTH_SESSION_SECRET are both needed): every new-paper request will be refused"
        )


# --- Google's signing keys ---------------------------------------------------
#
# Google rotates its keys every few days and publishes old and new together,
# so an hour-old copy is safe. An unknown key id means "rotated since we
# looked" or "forged token"; either way we look again — but at most once a
# minute, so random key ids cannot turn this endpoint into a fetch loop.
_JWKS_TTL_SECONDS = 3600.0
_JWKS_MIN_REFETCH_SECONDS = 60.0

_google_keys: dict[str, object] = {}
_google_keys_expire_at = 0.0
_google_keys_last_attempt = float("-inf")


def reset_google_keys() -> None:
    """Forget the cached keys (used by tests)."""
    global _google_keys, _google_keys_expire_at, _google_keys_last_attempt  # noqa: PLW0603
    _google_keys = {}
    _google_keys_expire_at = 0.0
    _google_keys_last_attempt = float("-inf")


async def _fetch_google_jwks() -> dict:
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(GOOGLE_JWKS_URL)
        resp.raise_for_status()
        return resp.json()


async def _google_signing_key(kid: str):
    global _google_keys, _google_keys_expire_at, _google_keys_last_attempt  # noqa: PLW0603
    now = time.monotonic()
    wanted = kid not in _google_keys or now >= _google_keys_expire_at
    if wanted and now - _google_keys_last_attempt >= _JWKS_MIN_REFETCH_SECONDS:
        _google_keys_last_attempt = now
        try:
            jwks = await _fetch_google_jwks()
            keys = {
                k["kid"]: jwt.PyJWK(k).key
                for k in jwks.get("keys", [])
                if k.get("kty") == "RSA" and k.get("kid")
            }
            if not keys:
                raise ValueError("no RSA keys in the JWKS document")
            _google_keys = keys
            _google_keys_expire_at = now + _JWKS_TTL_SECONDS
        except Exception as exc:
            # A stale copy is still Google's keys: keep verifying against it.
            logger.warning("Could not fetch Google's signing keys: %s", exc)
    key = _google_keys.get(kid)
    if key is not None:
        return key
    if not _google_keys:
        raise SignInUnavailable("Google's signing keys are unavailable")
    raise InvalidCredential("unknown signing key id")


# --- verifying a Google credential -------------------------------------------

async def verify_google_credential(credential: str) -> GoogleIdentity:
    """Who Google says this is. Raises InvalidCredential for a token we do not
    accept and SignInUnavailable when we cannot tell."""
    client_id = google_client_id()
    if not client_id:
        raise SignInUnavailable("GOOGLE_CLIENT_ID is not set")
    try:
        header = jwt.get_unverified_header(credential)
    except jwt.PyJWTError as exc:
        raise InvalidCredential("not a JWT") from exc
    kid = header.get("kid")
    # Pinned here AND in decode(): the token never gets to choose how it is
    # verified (no "none", no HS256 under the public key).
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise InvalidCredential(f"unexpected header alg={header.get('alg')!r}")
    key = await _google_signing_key(kid)
    try:
        claims = jwt.decode(
            credential,
            key,
            algorithms=["RS256"],
            audience=client_id,
            leeway=_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidCredential(type(exc).__name__) from exc
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise InvalidCredential(f"issuer {claims.get('iss')!r}")
    subject = claims.get("sub")
    email = claims.get("email")
    if not isinstance(subject, str) or not subject:
        raise InvalidCredential("no subject")
    if not isinstance(email, str) or not email:
        raise InvalidCredential("no email")
    # Access is granted by address (tools/account_access.py), so an address
    # Google has not verified must not get an account at all.
    if claims.get("email_verified") not in (True, "true"):
        raise InvalidCredential("email not verified")
    return GoogleIdentity(subject=subject, email=email.strip().lower())


# --- our session tokens ------------------------------------------------------

def issue_session_token(user_id: str, now: datetime | None = None) -> tuple[str, datetime]:
    """(token, expires_at as naive UTC — the API's datetime convention)."""
    secret = _session_secret()
    if not secret:
        raise SignInUnavailable("AUTH_SESSION_SECRET is not set")
    issued = now or datetime.now(UTC)
    expires = issued + session_ttl()
    token = jwt.encode(
        {"sub": user_id, "aud": SESSION_AUDIENCE, "iat": issued, "exp": expires},
        secret,
        algorithm="HS256",
    )
    return token, expires.replace(tzinfo=None)


def read_session_token(token: str) -> str | None:
    """The user id a session token was issued to, or None for anything that is
    not a live token of ours."""
    secret = _session_secret()
    if not secret:
        return None
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=SESSION_AUDIENCE,
            options={"require": ["exp", "sub", "aud"]},
        )
    except jwt.PyJWTError:
        return None
    subject = claims.get("sub")
    return subject if isinstance(subject, str) and subject else None


def bearer_token(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value else None


async def session_user(request: Request, db: AsyncSession) -> User | None:
    """The account behind this request's bearer token, or None. A disabled
    account IS returned — the caller says so with a 403 instead of sending the
    person round a sign-in loop that cannot succeed."""
    token = bearer_token(request)
    if not token:
        return None
    user_id = read_session_token(token)
    if not user_id:
        return None
    return await queries.get_user(db, user_id)

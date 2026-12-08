"""Who is asking: accounts through Cloudflare Access.

With ACCESS_HOSTS set, the app can be opened from the internet behind
Cloudflare Access. Access signs every request it lets through with a JWT in
the Cf-Access-Jwt-Assertion header. For those host names this module checks
that token (signature, audience, issuer, expiry) and takes the person's email
from it. Without a valid token, the request is refused: a request for a
public name that didn't come through Access must never reach the app.

Each email is its own account: its own home/work settings and stop alerts.
OWNER_EMAIL, and every request by any other name (the LAN, Tailscale), is
the owner, who keeps the settings and devices the app had before accounts.

The signature is checked here with the standard library (RSA PKCS#1 v1.5,
SHA-256, the only algorithm Access uses), so no crypto package is needed.
The padded message is rebuilt in full and compared as a whole, never parsed.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import contextvars
import hashlib
import hmac
import json
import logging
import time
from typing import Any, Iterator

import httpx2 as httpx
from starlette.types import ASGIApp, Receive, Scope, Send

from .web import HostCheck

log = logging.getLogger("metra.identity")

# The account of the request being handled: None is the owner.
current_user: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_user", default=None)


@contextlib.contextmanager
def as_user(user: str | None) -> Iterator[None]:
    """Act as `user` (None: the owner) inside the block, e.g. in a background
    task that works through every account's devices."""
    reset = current_user.set(user)
    try:
        yield
    finally:
        current_user.reset(reset)

HEADER = b"cf-access-jwt-assertion"
LEEWAY = 60                  # s of clock difference allowed on exp/nbf
KEYS_REFRESH = 6 * 3600      # s: fetch Access's signing keys again this often
KEYS_RETRY = 30              # s: at most one fetch this often for an unknown key id
# DER prefix of a SHA-256 DigestInfo (RFC 8017, 9.2 note 1).
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class TokenError(Exception):
    """The token is missing, malformed, or not one this app accepts."""


def user_key(email: str) -> str:
    """A short, stable, file-safe name for an account (the email itself is
    never used in a path)."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:24]


def _b64(part: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("bad encoding") from exc


def _int(part: str) -> int:
    return int.from_bytes(_b64(part), "big")


def rsa_sha256_ok(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256: true if `signature` signs `message`."""
    k = (n.bit_length() + 7) // 8
    if k < 256 or len(signature) != k:  # 2048-bit keys or bigger only
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = SHA256_PREFIX + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


class AccessVerifier:
    """Checks Cloudflare Access tokens for one Access application."""

    def __init__(self, team: str, aud: str, client: httpx.AsyncClient | None = None):
        self.team, self.aud = team, aud
        self.issuer = f"https://{team}"
        self.certs_url = f"https://{team}/cdn-cgi/access/certs"
        self._client = client
        self._keys: dict[str, tuple[int, int]] = {}
        self._fetched = float("-inf")  # never
        self._lock = asyncio.Lock()

    async def _fetch_keys(self) -> None:
        client = self._client or httpx.AsyncClient(timeout=10)
        try:
            r = await client.get(self.certs_url)
            r.raise_for_status()
            data = r.json()
        finally:
            if self._client is None:
                await client.aclose()
        keys: dict[str, tuple[int, int]] = {}
        for k in data.get("keys", []):
            if k.get("kty") == "RSA" and k.get("kid") and k.get("n") and k.get("e"):
                keys[k["kid"]] = (_int(k["n"]), _int(k["e"]))
        if not keys:
            raise TokenError("Access returned no signing keys")
        self._keys = keys

    async def key(self, kid: str) -> tuple[int, int]:
        if kid in self._keys and time.monotonic() - self._fetched < KEYS_REFRESH:
            return self._keys[kid]
        async with self._lock:
            now = time.monotonic()
            fresh = now - self._fetched < KEYS_REFRESH
            # A key we don't know yet (Access rotated its keys): fetch again, but at
            # most every KEYS_RETRY, so made-up key ids can't make us hammer Access.
            if not fresh or (kid not in self._keys and now - self._fetched >= KEYS_RETRY):
                try:
                    await self._fetch_keys()
                except Exception as exc:  # noqa: BLE001  (network, bad JSON)
                    log.warning("Could not fetch Cloudflare Access keys: %s", exc)
                self._fetched = now
        if kid not in self._keys:
            raise TokenError("unknown signing key")
        return self._keys[kid]

    async def email(self, token: str, now: float | None = None) -> str:
        """The verified email in `token`. TokenError if anything is off."""
        parts = token.split(".")
        if len(parts) != 3 or len(token) > 8192:
            raise TokenError("not a JWT")
        try:
            header: dict[str, Any] = json.loads(_b64(parts[0]))
            claims: dict[str, Any] = json.loads(_b64(parts[1]))
        except ValueError as exc:
            raise TokenError("bad JSON") from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise TokenError("bad JSON")
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise TokenError("unexpected algorithm")
        n, e = await self.key(header["kid"])
        if not rsa_sha256_ok(n, e, f"{parts[0]}.{parts[1]}".encode(), _b64(parts[2])):
            raise TokenError("bad signature")
        now = time.time() if now is None else now
        aud = claims.get("aud")
        if not (aud == self.aud or (isinstance(aud, list) and self.aud in aud)):
            raise TokenError("wrong audience")
        if claims.get("iss") != self.issuer:
            raise TokenError("wrong issuer")
        exp, nbf = claims.get("exp"), claims.get("nbf")
        if not isinstance(exp, (int, float)) or exp < now - LEEWAY:
            raise TokenError("expired")
        if isinstance(nbf, (int, float)) and nbf > now + LEEWAY:
            raise TokenError("not valid yet")
        email = claims.get("email")
        if not isinstance(email, str) or "@" not in email or len(email) > 254:
            raise TokenError("no email (service tokens aren't accounts)")
        return email.strip().lower()


class Identity:
    """Sets `current_user` (and scope["state"]["email"]) for each request.

    For ACCESS_HOSTS a valid Access token is required; the owner's email maps
    to the owner. Any other host name is the owner, as before accounts.
    """

    def __init__(self, app: ASGIApp, hosts: tuple[str, ...] = (), verifier: AccessVerifier | None = None,
                 owner_email: str | None = None):
        self.app = app
        self.hosts = frozenset(hosts)
        self.verifier = verifier
        self.owner = (owner_email or "").strip().lower() or None

    async def _refuse(self, send: Send, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode()
        await send({"type": "http.response.start", "status": 403, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        host = HostCheck.host_name(headers.get(b"host", b"").decode("latin-1"))
        user: str | None = None
        email: str | None = None
        if host in self.hosts:
            if self.verifier is None:
                await self._refuse(send, "Sign-in isn't set up on this server (ACCESS_TEAM / ACCESS_AUD).")
                return
            token = headers.get(HEADER, b"").decode("latin-1")
            try:
                email = await self.verifier.email(token)
            except TokenError as exc:
                log.info("Refused a request for %s: %s", host, exc)
                await self._refuse(send, "Please sign in again (reload the page).")
                return
            user = None if email == self.owner else email
        state = scope.setdefault("state", {})
        state["email"], state["via_access"] = email, host in self.hosts
        reset = current_user.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            current_user.reset(reset)

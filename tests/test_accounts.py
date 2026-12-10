"""Accounts through Cloudflare Access: the token check, and that each account
gets its own settings and alerts while the owner keeps theirs."""

import asyncio
import base64
import hashlib
import json
import secrets
import time

import pytest

from app import identity
from app.config import load_settings
from app.identity import AccessVerifier, TokenError, as_user, rsa_sha256_ok, user_key
from app.stop_alerts import ACCOUNT_PREFIX, StopAlerts
from app.user_settings import UserSettings
from app.web import ClientLimit
from tests.test_stop_alerts import PHONE, FakeNotifier
from tests.test_tracker import _app_with_fixture, tracker  # noqa: F401  (fixture)

TEAM = "example.cloudflareaccess.com"
AUD = "a" * 64
HOST = "trains.example.com"
OWNER = "owner@example.com"
FRIEND = "friend@example.com"


# ---- a test RSA key, made with the standard library ---------------------------------------
def _probable_prime(bits: int) -> int:
    while True:
        n = secrets.randbits(bits) | (1 << (bits - 1)) | 1
        if all(n % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) and _miller_rabin(n):
            return n


def _miller_rabin(n: int, rounds: int = 24) -> bool:
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(rounds):
        x = pow(secrets.randbelow(n - 3) + 2, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


@pytest.fixture(scope="module")
def key():
    e = 65537
    while True:
        p, q = _probable_prime(1024), _probable_prime(1024)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e and (p * q).bit_length() == 2048:
            return p * q, e, pow(e, -1, phi)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _sign(key, message: bytes) -> bytes:
    n, _, d = key
    k = (n.bit_length() + 7) // 8
    t = identity.SHA256_PREFIX + hashlib.sha256(message).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def token(key, email=FRIEND, *, aud=AUD, iss=f"https://{TEAM}", exp=None, alg="RS256", kid="k1", **extra):
    header = _b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    claims = {"aud": [aud], "iss": iss, "exp": exp if exp is not None else time.time() + 600,
              "iat": time.time(), "type": "app", **extra}
    if email is not None:
        claims["email"] = email
    body = _b64(json.dumps(claims).encode())
    return f"{header}.{body}.{_b64(_sign(key, f'{header}.{body}'.encode()))}"


@pytest.fixture()
def keys(key, monkeypatch):
    """Access's signing keys, as if fetched from the team's /certs."""
    async def fake_fetch(self):
        self._keys = {"k1": (key[0], key[1])}
    monkeypatch.setattr(AccessVerifier, "_fetch_keys", fake_fetch)
    return key


def run(coro):
    return asyncio.run(coro)


# ---- the token check ------------------------------------------------------------------------
def test_signature_check(key):
    n, e, _ = key
    sig = _sign(key, b"hello")
    assert rsa_sha256_ok(n, e, b"hello", sig)
    assert not rsa_sha256_ok(n, e, b"hellO", sig)                 # other message
    assert not rsa_sha256_ok(n, e, b"hello", sig[:-1] + bytes([sig[-1] ^ 1]))
    assert not rsa_sha256_ok(n, e, b"hello", sig[1:])             # wrong length
    assert not rsa_sha256_ok(n, e, b"hello", n.to_bytes(256, "big"))  # not below n
    assert not rsa_sha256_ok(n, e, b"hello", b"\x00" * 256)


def test_a_valid_token_gives_the_email(keys):
    v = AccessVerifier(TEAM, AUD)
    assert run(v.email(token(keys, "Friend@Example.com"))) == FRIEND


@pytest.mark.parametrize("change", [
    {"aud": "b" * 64}, {"iss": "https://other.cloudflareaccess.com"}, {"exp": time.time() - 3600},
    {"alg": "none"}, {"alg": "HS256"}, {"kid": "unknown"}, {"email": None},
    {"nbf": time.time() + 3600},
])
def test_tokens_that_are_refused(keys, change):
    v = AccessVerifier(TEAM, AUD)
    with pytest.raises(TokenError):
        run(v.email(token(keys, **change)))


def test_a_token_signed_by_another_key_is_refused(keys):
    other = (keys[0], keys[1], keys[2] - 2)  # a different private exponent: a bad signature
    with pytest.raises(TokenError):
        run(AccessVerifier(TEAM, AUD).email(token(other)))
    for junk in ("", "a.b", "a.b.c", "x" * 9000):
        with pytest.raises(TokenError):
            run(AccessVerifier(TEAM, AUD).email(junk))


def test_unknown_key_ids_are_fetched_again_at_most_every_30_seconds(key, monkeypatch):
    calls = []

    async def fetch(self):
        calls.append(1)
        self._keys = {"k1": (key[0], key[1])}
    monkeypatch.setattr(AccessVerifier, "_fetch_keys", fetch)
    v = AccessVerifier(TEAM, AUD)
    for _ in range(5):
        with pytest.raises(TokenError):
            run(v.email(token(key, kid="made-up")))
    assert len(calls) == 1
    run(v.email(token(key)))
    assert len(calls) == 1  # known key: no fetch


# ---- settings and the environment ----------------------------------------------------------
def test_config(monkeypatch):
    monkeypatch.setenv("ACCESS_HOSTS", "Trains.Example.com, b.example.com")
    monkeypatch.setenv("ACCESS_TEAM", "https://Example.cloudflareaccess.com/")
    monkeypatch.setenv("ACCESS_AUD", AUD)
    monkeypatch.setenv("OWNER_EMAIL", "Owner@Example.com")
    s = load_settings()
    assert s.access_hosts == (HOST, "b.example.com") and s.access_team == TEAM
    assert s.owner_email == OWNER and s.access_enabled
    assert AUD not in s.summary() and OWNER not in s.summary()
    monkeypatch.delenv("ACCESS_AUD")
    s = load_settings()
    assert not s.access_enabled and any("ACCESS_AUD" in w for w in s.warnings)


def test_each_account_has_its_own_settings_file(tmp_path):
    store = UserSettings(tmp_path / "settings.json")
    store.update({"home_station": "OWNER_HOME"})
    with as_user(FRIEND):
        assert store.load()["home_station"] is None
        store.update({"home_station": "FRIEND_HOME"})
        assert store.load()["home_station"] == "FRIEND_HOME"
    assert store.load()["home_station"] == "OWNER_HOME"
    assert json.loads((tmp_path / "settings.json").read_text())["home_station"] == "OWNER_HOME"
    path = tmp_path / "users" / user_key(FRIEND) / "settings.json"
    assert json.loads(path.read_text())["home_station"] == "FRIEND_HOME"
    assert FRIEND not in str(path)


def test_the_spam_limit_counts_per_account():
    assert ClientLimit.client_key({"client": ("10.0.0.1", 1), "state": {"email": FRIEND}}) == f"user:{FRIEND}"
    assert ClientLimit.client_key({"client": ("10.0.0.1", 1), "state": {"email": None}}) == "10.0.0.1"
    assert ClientLimit.client_key({"client": ("10.0.0.1", 1)}) == "10.0.0.1"


def test_an_account_has_one_device_that_lasts(tracker, tmp_path):  # noqa: F811
    a = StopAlerts(tracker, tmp_path, FakeNotifier())
    d = a.account_device(FRIEND)
    assert d.id == ACCOUNT_PREFIX + user_key(FRIEND) and d.user == FRIEND
    assert a.account_device("FRIEND@example.com").topic == d.topic
    with pytest.raises(ValueError):
        a.device(d.id)  # no browser may ask for an account's device
    again = StopAlerts(tracker, tmp_path, FakeNotifier())
    assert again.devices[d.id].user == FRIEND and again.devices[d.id].topic == d.topic


# ---- the whole app --------------------------------------------------------------------------
def _app(tracker, tmp_path, monkeypatch):  # noqa: F811
    return _app_with_fixture(tracker, tmp_path, monkeypatch, ALLOWED_HOSTS="testserver",
                             ACCESS_HOSTS=HOST, ACCESS_TEAM=TEAM, ACCESS_AUD=AUD, OWNER_EMAIL=OWNER,
                             STOP_ALERTS="true")


def test_public_names_need_a_valid_access_token(tracker, tmp_path, monkeypatch, keys):  # noqa: F811
    main, c = _app(tracker, tmp_path, monkeypatch)
    url = f"http://{HOST}"
    for path in ("/", "/api/me", "/api/settings", "/app.js"):
        r = c.get(url + path)
        assert r.status_code == 403 and "sign in" in r.text.lower(), path
        assert r.headers["x-frame-options"] == "DENY"  # refusals get the safety headers too
    bad = token(keys, aud="b" * 64)
    assert c.get(url + "/api/me", headers={"Cf-Access-Jwt-Assertion": bad}).status_code == 403
    r = c.get(url + "/api/me", headers={"Cf-Access-Jwt-Assertion": token(keys)})
    assert r.json() == {"account": "user", "email": FRIEND, "sign_out": "/cdn-cgi/access/logout"}
    r = c.get(url + "/api/me", headers={"Cf-Access-Jwt-Assertion": token(keys, OWNER)})
    assert r.json()["account"] == "owner"
    # Other names (home network, Tailscale) are the owner's, without a token.
    assert c.get("http://testserver/api/me").json() == {"account": "owner", "email": None, "sign_out": None}
    assert c.get("http://unknown.example.com/api/me").status_code == 400  # host check still applies


def test_accounts_get_their_own_settings_and_alerts(tracker, tmp_path, monkeypatch, keys):  # noqa: F811
    main, c = _app(tracker, tmp_path, monkeypatch)
    main.app.state.stop_alerts.notifier = FakeNotifier()
    friend = {"Cf-Access-Jwt-Assertion": token(keys)}
    owner_via_web = {"Cf-Access-Jwt-Assertion": token(keys, OWNER), "X-Device-Id": PHONE}
    url = f"http://{HOST}"

    assert c.put("/api/settings", json={"home_station": "A"}).status_code == 200            # owner, LAN
    assert c.get(url + "/api/settings", headers=friend).json()["home_station"] is None
    assert c.put(url + "/api/settings", json={"home_station": "B"}, headers=friend).status_code == 200
    assert c.get(url + "/api/settings", headers=friend).json()["home_station"] == "B"
    assert c.get("/api/settings").json()["home_station"] == "A"
    assert c.get(url + "/api/settings", headers=owner_via_web).json()["home_station"] == "A"

    owner_topic = c.get("/api/stop-alerts", headers={"X-Device-Id": PHONE}).json()["subscribe"]["topic"]
    friend_topic = c.get(url + "/api/stop-alerts", headers=friend).json()["subscribe"]["topic"]
    assert friend_topic != owner_topic
    # A friend's alerts follow the account, whatever device id the browser sends.
    other_browser = {**friend, "X-Device-Id": "z" * 32}
    assert c.get(url + "/api/stop-alerts", headers=other_browser).json()["subscribe"]["topic"] == friend_topic
    # The owner signed in on the web keeps their own devices.
    assert c.get(url + "/api/stop-alerts", headers=owner_via_web).json()["subscribe"]["topic"] == owner_topic
    # Nobody can ask for an account's device by id.
    acct = {"X-Device-Id": ACCOUNT_PREFIX + user_key(FRIEND)}
    assert c.get("/api/stop-alerts", headers=acct).status_code == 400

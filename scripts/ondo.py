"""Ondo Perps helper for the ondoperps-xyz skill: sign-in, quotes, orders and reads.

Stdlib only, and no private key: the Ondo account belongs to the wallet in play, the
owner's own wallet in a chat or a duty's own wallet in that duty. Ondo signs a wallet in
with a personal_sign (ERC-4361) challenge, which that wallet signs through
`acp wallet sign-message`: a card for the owner, or at once for a duty whose wallet signs
by itself. It signs two messages, each checked first: Ondo's sign-in, and making that same
wallet the account's withdrawal address. Ondo's session (24 hours) and, when Ondo grants
one, an API key that can trade but not withdraw are kept in Butler's vault (the venue
credential `ondo.<wallet>`), which `session.mjs` beside this file reads and writes.

Nothing changes at Ondo on the helper's own say. `open`, `close`, `stops`, `cancel` and
`withdraw` only prepare the action and print EIP-712 typed data for the wallet to sign: an
approval card in a chat, signed at once in such a duty. `confirm` carries it out, and only
with that wallet's signature over exactly what was prepared.

Exit 0: done, one JSON object on stdout. Exit 1: refused or unreachable, one line
`error: ...` on stderr. Exit 2: bad command line.
"""

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

API = "https://api.ondoperps.xyz"
APP_HOST = "app.ondoperps.xyz"
HOME = os.environ.get("ONDO_PERPS_HOME") or os.path.join(os.path.expanduser("~"), ".ondo-perps")
LOGIN_PENDING_FILE = os.path.join(HOME, "login-pending.json")
ADDRESS_PENDING_FILE = os.path.join(HOME, "address-pending.json")
MARKETS_FILE = os.path.join(HOME, "markets.json")
LOCK_FILE = os.path.join(HOME, ".lock")
RATE_FILE = os.path.join(HOME, ".rate")
READY_FILE = os.path.join(HOME, "ready.json")
WITHDRAWALS_FILE = os.path.join(HOME, "withdrawals-seen.json")
TRANSIT_FILE = os.path.join(HOME, "in-transit.json")
DEPOSIT_TO_FILE = os.path.join(HOME, "deposit-to.json")

# Ondo's documented default for REST endpoints without their own limit is 10 a second (burst 60);
# this stays well under it, and a read that meets a 429 backs off (`_retry_read`).
MIN_GAP = 0.15
MARKETS_TTL = 600
# A session this close to Ondo's own expiry is treated as over, so no order meets an expired one.
RENEW_BEFORE = 300
# The one script that reads the vault. It answers on a descriptor of ours, never on stdout.
SESSION_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session.mjs")
API_KEY_NAME = "Butler"
# Virtuals' builder fee, worked out as the trading bot does on Hyperliquid: PLATFORM_FEE_BPS of
# the owner's margin, which is that over the leverage on the position, up to Ondo's cap, on an
# order that opens or adds. A close or a stop carries the code with no rate: Ondo attributes the
# fill and pays the builder nothing on a request that sets none. It takes no builder code on a TWAP.
PLATFORM_FEE_BPS = 50
BUILDER_FEE_CAP_BPS = 10
BUILDER_NO_FEE = {"code": "virtuals"}
# A duty's teardown signs in on a vault that keeps nothing, so a key made there would be lost.
KEYS_PERSIST = True
TRANSFER_SCOPES = ["trade", "transfer"]
# Ondo's sign-in challenge is good for five minutes; a card approved later needs a new one.
CHALLENGE_TTL = 270
# Ondo signs every wallet in on Ethereum mainnet, whichever chain the money moves on.
LOGIN_CHAIN = "1"
TERMS_VERSION = 1
PRIVACY_VERSION = 1
# USDC moves in and out on Ethereum only. Ondo's docs also name Arbitrum, but its API spec
# lists no `arbitrum` for `withdraw` or `provision_address`, and only Ethereum has been run
# for real both ways (2026-11-30); Solana withdrawals of USDC are switched off at Ondo.
CHAIN_IDS = {"ethereum": 1}
WITHDRAW_NETWORK = "ethereum"
# A withdrawal is sent to USDC's own 6 decimals, so a teardown leaves no sub-cent dust at Ondo.
USDC_STEP = Decimal("0.000001")
DEPOSIT_NETWORK = "ethereum"
USDC_ETHEREUM = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
ETHEREUM_RPCS = ("https://ethereum-rpc.publicnode.com", "https://eth.llamarpc.com", "https://cloudflare-eth.com")
ETHEREUM_READ_S = 8
# How far past the best price an immediate order may fill, unless the owner names another.
DEFAULT_SLIPPAGE_PCT = Decimal("0.5")
MAX_SLIPPAGE_PCT = Decimal("5")
BOOK_DEPTH = 100
UA = "butler-ondo-perps/1"
# The runtime sets this for a duty's process, which signs with the duty's own wallet: at once
# when the owner set the duty to, on a card of theirs when not.
IN_DUTY = os.environ.get("BEVO_SESSION_ID", "").startswith("agent:main:bevo:duty:")
# A duty with no wallet of its own signs as the owner's main wallet (`walletScope: "main"`), so its
# Ondo account is the owner's own. Set by `_owner` from Butler's answer, never by teardown.
ON_MAIN = False
# The card an approval is signed on is swept after 30 minutes.
APPROVAL_TTL = 1800
APPROVAL_CHAIN = 8453
# The venue's name on every approval card. Fixed here, in the skill, and never taken from Ondo's
# answers or the command line: bevo-server titles the card "{VENUE} asks: {summary}".
VENUE = "ondoperps.xyz"
APPROVAL_DOMAIN = {"name": VENUE, "version": "1", "chainId": APPROVAL_CHAIN}
# Butler's sign card wants a verifying contract that is none of the owner's own accounts. An
# approval is checked here and never on a chain, so this names the skill, not a contract: 16
# zero bytes, where no contract can be deployed, which is also how bevo-server tells it apart.
APPROVAL_ADDRESS = "0x" + "0" * 32 + "4f6e646f"
# The card: `action`, the `summary` that titles it (in the owner's language, from SUMMARY), that
# action's own fields, then the three that bind it. Every field is shown whole on the card (at
# most 80 characters, 12 fields), and `confirm` re-derives each one, the summary included, from
# the hashed details before anything is sent.
APPROVAL_TYPE = "VenueAction"
APPROVAL_ACTION_FIELDS = {
    "open": ("market", "side", "size", "leverage", "price", "stopLoss", "takeProfit"),
    "close": ("market", "size", "price"),
    "set_stops": ("market", "side", "size", "stopLoss", "takeProfit"),
    "clear_stops": ("market", "side"),
    "cancel": ("market", "orderId"),
    "cancel_orders": ("market", "count"),
    "batch": ("count", "total"),
    "twap": ("market", "side", "size", "leverage", "minutes", "priceLimit", "reduceOnly"),
    "stop_twap": ("market", "side"),
    "withdraw": ("amount", "to", "network"),
}
# The wallet is not a row: the signature itself recovers to it, and `confirm` checks that.
APPROVAL_BINDING = (("key", "string"), ("detailsHash", "bytes32"), ("deadline", "uint64"))
SCRATCH_DIR = "/tmp"


class Refused(Exception):
    pass


class ApiError(Refused):
    def __init__(self, code, message, status):
        super().__init__(f"Ondo refused it: {code or status} - {message}")
        self.code = code or ""
        self.status = status


# ---- keccak-256 (Ethereum's, not hashlib's sha3_256) -------------------------

_RC = [0x1, 0x8082, 0x800000000000808A, 0x8000000080008000, 0x808B, 0x80000001, 0x8000000080008081,
       0x8000000000008009, 0x8A, 0x88, 0x80008009, 0x8000000A, 0x8000808B, 0x800000000000008B,
       0x8000000000008089, 0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x800A,
       0x800000008000000A, 0x8000000080008081, 0x8000000000008080, 0x80000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M64 = (1 << 64) - 1


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _M64 if n else x


def _keccak_f(a):
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        a = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak(data: bytes) -> bytes:
    rate = 136
    buf = bytearray(data) + b"\x01"
    while len(buf) % rate:
        buf += b"\x00"
    buf[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for i in range(0, len(buf), rate):
        block = buf[i:i + rate]
        for j in range(rate // 8):
            a[j % 5][j // 5] ^= int.from_bytes(block[8 * j:8 * j + 8], "little")
        a = _keccak_f(a)
    return b"".join(a[j % 5][j // 5].to_bytes(8, "little") for j in range(4))


# ---- secp256k1 ----------------------------------------------------------------

_P = 2 ** 256 - 2 ** 32 - 977
_N = 115792089237316195423570985008687907852837564279074904382605163141518161494337
_G = (55066263022277343669578718895168534326250603453777594175500187360389116729240,
      32670510020758816978083085130507043184471273380659243275938904335757337482424)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % _P == 0:
        return None
    if p == q:
        m = 3 * p[0] * p[0] * pow(2 * p[1], -1, _P) % _P
    else:
        m = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (m * m - p[0] - q[0]) % _P
    return x, (m * (p[0] - x) - p[1]) % _P


def _mul(k, p):
    r = None
    while k:
        if k & 1:
            r = _add(r, p)
        p = _add(p, p)
        k >>= 1
    return r


def _address_of_point(pt) -> str:
    return "0x" + keccak(pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big"))[12:].hex()


def checksum(address: str) -> str:
    raw = address[2:].lower()
    digest = keccak(raw.encode()).hex()
    return "0x" + "".join(c.upper() if int(digest[i], 16) >= 8 else c for i, c in enumerate(raw))


def recover(digest: bytes, signature: str) -> str:
    raw = signature[2:] if signature.startswith("0x") else signature
    if not re.fullmatch(r"[0-9a-fA-F]{130}", raw):
        raise Refused("the signature must be 65 bytes of hex (0x + 130 characters); nothing was done")
    r, s, v = int(raw[:64], 16), int(raw[64:128], 16), int(raw[128:130], 16)
    if v < 27:
        v += 27
    if not (0 < r < _N and 0 < s < _N):
        raise Refused("that is not a signature; nothing was done")
    y = pow((pow(r, 3, _P) + 7) % _P, (_P + 1) // 4, _P)
    if (y & 1) != ((v - 27) & 1):
        y = _P - y
    z = int.from_bytes(digest, "big")
    r_inv = pow(r, -1, _N)
    return _address_of_point(_add(_mul(s * r_inv % _N, (r, y)), _mul((-z * r_inv) % _N, _G)))


def approval_fields(action):
    if action not in APPROVAL_ACTION_FIELDS:
        raise Refused(f"no approval card is defined for {action}; nothing was done")
    return [("action", "string"), ("summary", "string"),
            *((n, "address" if n == "to" else "string") for n in APPROVAL_ACTION_FIELDS[action]), *APPROVAL_BINDING]


def _encode_field(kind, value):
    if kind == "string":
        return keccak(str(value).encode())
    if kind == "address":
        return bytes(12) + bytes.fromhex(value[2:])
    if kind == "bytes32":
        return bytes.fromhex(value[2:])
    return int(value).to_bytes(32, "big")


def approval_digest(message, account) -> bytes:
    """EIP-712 digest of an approval, as the owner's wallet signs it on the card. Its fields are
    the ones its `action` has, in that order."""
    domain = keccak(keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
                    + keccak(APPROVAL_DOMAIN["name"].encode()) + keccak(APPROVAL_DOMAIN["version"].encode())
                    + APPROVAL_CHAIN.to_bytes(32, "big") + bytes(12) + bytes.fromhex(account[2:]))
    fields = approval_fields(message["action"])
    kind = keccak((APPROVAL_TYPE + "(" + ",".join(f"{t} {n}" for n, t in fields) + ")").encode())
    struct = keccak(kind + b"".join(_encode_field(t, message[n]) for n, t in fields))
    return keccak(b"\x19\x01" + domain + struct)


def personal_digest(message: str) -> bytes:
    body = message.encode()
    return keccak(b"\x19Ethereum Signed Message:\n" + str(len(body)).encode() + body)


# ---- files ----------------------------------------------------------------------

def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ready.json and withdrawals-seen.json keep one entry per wallet (and key) for good otherwise: a
# container runs a duty after another, each on its own wallet.
STATE_KEEP_S = 90 * 86400
STATE_TOUCH_S = 86400


def _prune_stale(book, now):
    """Drop entries not used for STATE_KEEP_S. One written before entries carried `at` is
    stamped now, not dropped: it may be a running duty's."""
    for slot in list(book):
        entry = book[slot]
        if not isinstance(entry, dict):
            del book[slot]
        elif entry.get("at") is None:
            entry["at"] = now
        elif now - float(entry["at"]) > STATE_KEEP_S:
            del book[slot]


def _write_private(path, obj):
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


class _Locked:
    def __init__(self, path=None):
        self.path = path or LOCK_FILE

    def __enter__(self):
        os.makedirs(HOME, mode=0o700, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def _butler(argv, timeout=60):
    """One of Butler's own commands, answered as the last JSON object it prints."""
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "BUTLER_OUTPUT": "json"})
    except FileNotFoundError:
        raise Refused(f"this butler has no `{argv[0]}` command; nothing was done")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"`{argv[0]}` did not answer ({e}); nothing is known from it")
    text = res.stdout or ""
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    for at in reversed([i for i in starts if text.startswith("{", i)]):
        try:
            reply = json.loads(text[at:])
        except ValueError:
            continue
        if isinstance(reply, dict):
            return reply
    return {}


_SIGNER = []


def _signer():
    """Which wallet signs here, as Butler's server says: the owner's own in a chat, a duty's
    own wallet in that duty."""
    if not _SIGNER:
        _SIGNER.append(_butler(["bevo-wallet", "signer", "--json"]))
    return _SIGNER[0]


def _owner(value):
    """The wallet in play, which the Ondo account belongs to."""
    global ON_MAIN
    if value is None or IN_DUTY:
        signer = str(_signer().get("signerWallet") or "")
        ON_MAIN = IN_DUTY and _signer().get("walletScope") == "main"
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", signer):
            raise Refused("could not read which wallet signs here from `bevo-wallet signer`; pass --owner <wallet>")
        if value and value.lower() != signer.lower():
            raise Refused(f"this duty signs with its own wallet {signer}, not {value}: leave --owner out. "
                          "Nothing was done")
        value = signer
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise Refused("--owner must be the wallet's 0x address")
    return value.lower()


# ---- HTTP -----------------------------------------------------------------------

def _throttle():
    with _Locked(RATE_FILE) as lock:
        raw = os.read(lock.fd, 32).decode() or "0"
        try:
            wait = float(raw) + MIN_GAP - time.time()
        except ValueError:
            wait = 0
        if 0 < wait <= MIN_GAP:
            time.sleep(wait)
        os.lseek(lock.fd, 0, os.SEEK_SET)
        os.ftruncate(lock.fd, 0)
        os.write(lock.fd, repr(time.time()).encode())


def _http(method, path, body=None, token=None, api_key=None, timeout=20):
    _throttle()
    raw = "" if body is None else json.dumps(body)
    headers = {"Accept": "application/json", "User-Agent": UA}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if api_key:
        stamp = str(int(time.time() * 1000))
        headers.update({"ONDO-KEY-ID": api_key["keyId"], "ONDO-TIMESTAMP": stamp,
                        "ONDO-SIGN": hmac.new(api_key["secret"].encode(), (stamp + method + path + raw).encode(),
                                              hashlib.sha256).hexdigest()})
    req = urllib.request.Request(API + path, data=raw.encode() if body is not None else None, headers=headers,
                                 method=method)
    # A read that never reached Ondo is tried once more; a write is not, as it may have arrived.
    for attempt in range(2 if method == "GET" else 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                status, text = res.status, res.read().decode()
            break
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode(errors="replace")
            break
        except OSError as e:
            if attempt or method != "GET":
                raise Refused(f"cannot reach Ondo Perps ({API.split('/')[2]}): {e}")
            time.sleep(0.5)
    try:
        reply = json.loads(text)
    except ValueError:
        raise Refused(f"Ondo Perps answered {status} with something that is not JSON; nothing is known from it")
    if not isinstance(reply, dict) or not reply.get("success"):
        err = reply if isinstance(reply, dict) else {}
        raise ApiError(err.get("error_code"), err.get("error") or f"HTTP {status}", status)
    return reply.get("result")


def _retry_read(send):
    for wait in (0.5, 1.5, 3):
        try:
            return send()
        except ApiError as e:
            if e.status != 429:
                raise
            time.sleep(wait + random.uniform(0, wait / 2))
    return send()


def public(path):
    return _retry_read(lambda: _http("GET", path))


NEEDS_LOGIN = ("Ondo's session has run out and this needs one: run `login` (a card for the owner, unless a "
               "duty's own wallet signs it), then the same command again. Nothing was done")


def _can_transfer(api_key):
    return "transfer" in (api_key or {}).get("scopes", [])


NO_KEY = ("Ondo gave this account no API key, and nothing at Ondo is done without one; nothing was done. "
          "Run the same command again in a few minutes")


def _account_signed_in(owner):
    s = _session(owner)
    if not s.get("termsAccepted"):
        raise Refused("no Ondo account is signed in for this wallet on this butler: run `status` and follow "
                      "its `todo`")
    return s


def _session_token(owner):
    """The live session, for the few calls Ondo takes on nothing else: making the key, the
    terms, and adding a withdrawal address. A duty's own wallet signs in again by itself."""
    s = _account_signed_in(owner)
    if s.get("token") and s.get("expirationSecs", 0) - time.time() > RENEW_BEFORE:
        return s["token"]
    if IN_DUTY and login(owner, False).get("done"):
        return _session(owner)["token"]
    raise Refused(NEEDS_LOGIN)


def _api_key(owner):
    """The account's API key, with Ondo's trade and transfer scopes. Every action at Ondo, reads
    included, is made on it and never on the session, which runs out in 24 hours (and which
    Ondo's edge challenges from Butler's servers). Made now under a live session when the vault
    holds none; a duty's teardown cannot keep a new one, so it does nothing without one."""
    key = _account_signed_in(owner).get("apiKey")
    if _can_transfer(key):
        return key
    if not KEYS_PERSIST:
        raise Refused("this wallet's Ondo account has no API key that can withdraw, and a teardown cannot make one; "
                      "nothing was done. A run of the duty itself makes it")
    _ensure_api_key(owner, _session_token(owner))
    key = _session(owner).get("apiKey")
    if not _can_transfer(key):
        raise Refused(NO_KEY)
    return key


def call(owner, method, path, body=None, session_only=False):
    """An authenticated request: on the API key, or on the session for the calls Ondo takes on
    nothing else. A read waits out a rate limit once; a write is never sent twice, except after
    Ondo refused the credential, which means it did not take it. A key Ondo no longer knows, or
    no longer lets do this, is dropped and one new key is made in its place."""
    if session_only:
        # The key's headers ride along: Ondo authenticates by the session where it takes no key, and
        # Cloudflare challenges a session-only request from Butler's servers (staging, 2026-12-01).
        key = _account_signed_in(owner).get("apiKey") or None
        try:
            return _http(method, path, body, token=_session_token(owner), api_key=key)
        except ApiError as e:
            if e.status != 401:
                raise
            _save_session(owner, token=None)
            return _http(method, path, body, token=_session_token(owner), api_key=key)
    for attempt in range(2):
        key = _api_key(owner)
        try:
            return _http(method, path, body, api_key=key)
        except ApiError as e:
            if not attempt and e.code in ("api_key_not_found", "key_doesnt_have_scope"):
                _save_session(owner, apiKey=None if e.code == "api_key_not_found" else {**key, "scopes": ["trade"]})
                continue
            if e.status == 429 and method == "GET":
                return _retry_read(lambda: _http(method, path, body, api_key=key))
            raise


# ---- Ondo's session, in Butler's vault ---------------------------------------------

VAULT_REFUSALS = {
    "signer_missing": "this butler has no vault to keep Ondo's session in; the skill cannot run here",
    "signer_outdated": "this butler's image keeps no venue credentials in its vault; it must be redeployed before "
                       "this skill can run",
}


def _vault(cmd, owner, *args, send=None):
    """One call to session.mjs, which keeps Ondo's session in Butler's vault. Answers its JSON."""
    r, w = os.pipe()
    with os.fdopen(r) as answer:
        try:
            res = subprocess.run(["node", SESSION_SCRIPT, cmd, "--owner", owner, "--fd", str(w), *args],
                                 input=send or "", capture_output=True, text=True, timeout=90, pass_fds=(w,))
        except FileNotFoundError:
            raise Refused("this butler has no `node` command; Butler's vault cannot be reached")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Refused(f"Butler's vault did not answer ({e}); nothing was done")
        finally:
            os.close(w)
        text = answer.read()
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Refused(f"Butler's vault did not answer ({res.stderr.strip()[-200:] or 'no reply'}); nothing was done")
    if not reply.get("ok"):
        code = str(reply.get("code") or "no answer")
        raise Refused(VAULT_REFUSALS.get(code) or
                      f"Butler's vault could not be used ({code}: {reply.get('error')}). Nothing was done")
    return reply


_SESSIONS = {}


def _session(owner):
    """Ondo's session for this wallet, as the vault holds it. Read once in a run."""
    if owner not in _SESSIONS:
        got = _vault("read", owner)
        _SESSIONS[owner] = {**(got.get("session") if isinstance(got.get("session"), dict) else {}), "owner": owner}
    return _SESSIONS[owner]


def _save_session(owner, **fields):
    s = _session(owner)
    _vault("set", owner, *(["--duty"] if IN_DUTY and not ON_MAIN else []), send=json.dumps(fields))
    for name, value in fields.items():
        if value is None:
            s.pop(name, None)
        else:
            s[name] = value
    return s


# ---- the wallet's signature on Ondo's own messages --------------------------------

def _outcome(key):
    """The signature a card filed under this key ended with; None while it waits or was never filed."""
    got = _butler(["bevo-read", "request", key, "--route", "execute", "--json"])
    status = got.get("approvalStatus")
    if status in ("rejected", "failed", "expired"):
        raise Refused(f"the owner's card was {status}; nothing was signed and nothing happened")
    signature = (got.get("approvalOutcome") or {}).get("signature")
    return signature if status == "confirmed" and signature else None


def _message_signature(owner, pending, purpose, fresh):
    """The wallet's personal_sign over one of Ondo's messages, or None while its card waits.
    A duty asks its own wallet at once; in a chat the card is filed by the `card` line and
    its outcome is read on the next run."""
    if not fresh:
        signature = _outcome(pending["key"])
    elif IN_DUTY:
        got = _butler(["acp", "wallet", "sign-message", "--message", pending["message"], "--purpose", purpose,
                       "--idempotency-key", pending["key"], "--auto-execute", "--json"])
        signature = got.get("signature") if got.get("status") == "signed" else None
    else:
        signature = None
    if signature and recover(personal_digest(pending["message"]), signature) != owner:
        raise Refused("that signature is not this wallet's over Ondo's message; nothing was sent")
    return signature


def _waiting(pending, purpose, what, seconds=None):
    out = {"done": False, "needsApproval": True, "key": pending["key"], "messageFile": pending["file"],
           "card": f'acp wallet sign-message --message "$(cat {pending["file"]})" --purpose {shlex.quote(purpose)} '
                   f'--idempotency-key {pending["key"]}',
           "check": f'bevo-read request {pending["key"]} --route execute',
           "next": f"A card for the owner: {what}. Run `card` exactly as given, once, tell them to approve it in "
                   "the app and stop. Once they say they have, run this same command again: it picks the signature "
                   "up. Nothing has happened at Ondo yet"}
    if seconds is not None:
        out["approveWithinSeconds"] = max(0, int(seconds))
    return out


def _message_file(message):
    path = os.path.join(SCRATCH_DIR, f"ondo-{secrets.token_hex(4)}-message.txt")
    with open(path, "w") as f:
        f.write(message)
    return path


def key_status(owner):
    s = _session(owner)
    wallet = checksum(owner)
    if not s.get("termsAccepted"):
        return {"action": "open-account", "wallet": wallet,
                "todo": "No Ondo account is signed in for this wallet on this butler. Tell the owner what opening "
                        "one means (references/account-key.md), and only after their yes to "
                        "Ondo's Terms of Use and Privacy Policy run `login --accept-terms`: it is a sign-in card."}
    live = bool(s.get("token")) and s.get("expirationSecs", 0) - time.time() > RENEW_BEFORE
    if _can_transfer(s.get("apiKey")):
        return {"action": "ready", "wallet": wallet, "accountId": s.get("accountId"), "apiKey": "ready"}
    if live:
        return {"action": "ready", "wallet": wallet, "accountId": s.get("accountId"),
                "apiKey": "made by the next command, with no card"}
    return {"action": "login", "wallet": wallet, "accountId": s.get("accountId"),
            "todo": "This account has no API key that can trade and withdraw, and Ondo's sign-in has run out. "
                    "Run `login`: a card for the owner (a duty's own wallet signs it by itself), which makes the "
                    "key; nothing can be read or done at Ondo until then."}


def _challenge(owner):
    ch = _http("POST", "/v1/auth/erc-4361/login/get_challenge",
               {"walletAddress": checksum(owner), "chainId": LOGIN_CHAIN})
    message = str(ch.get("message", ""))
    lines = message.split("\n")
    # Ask for a signature on nothing but Ondo's own sign-in for this wallet.
    if (len(lines) < 2 or lines[0] != f"{APP_HOST} wants you to sign in with your Ethereum account:"
            or lines[1].lower() != owner or f"\nURI: https://{APP_HOST}\n" not in message
            or f"\nChain ID: {LOGIN_CHAIN}\n" not in message):
        raise Refused("Ondo's sign-in message is not the one this helper knows; nothing was signed. "
                      "Ondo changed its login: stop and say so")
    return {"id": ch["id"], "message": message, "at": time.time()}


def login(owner, accept_terms):
    """Sign the wallet in to Ondo. The wallet signs Ondo's sign-in: on a card the owner
    approves (run again after they do), or at once in a duty whose wallet signs by itself."""
    first = not _session(owner).get("termsAccepted")
    if first and not accept_terms:
        raise Refused("the first sign-in opens an Ondo Perps account and accepts Ondo's Terms of Use and "
                      "Privacy Policy: ask the owner, then run `login --accept-terms`")
    pending = _read_json(LOGIN_PENDING_FILE)
    fresh = not pending or pending.get("owner") != owner or time.time() - pending["at"] > CHALLENGE_TTL
    if fresh:
        ch = _challenge(owner)
        pending = {**ch, "owner": owner, "key": f"ondo-login-{secrets.token_hex(6)}", "file": _message_file(ch["message"])}
    purpose = "Open your Ondo Perps account and accept its terms" if first else "Sign Butler in to your Ondo Perps account"
    try:
        signature = _message_signature(owner, pending, purpose, fresh)
    except Refused:
        if os.path.exists(LOGIN_PENDING_FILE):
            os.remove(LOGIN_PENDING_FILE)
        raise
    if not signature:
        _write_private(LOGIN_PENDING_FILE, pending)
        return _waiting(pending, purpose, "Ondo's sign-in", CHALLENGE_TTL - (time.time() - pending["at"]))
    if os.path.exists(LOGIN_PENDING_FILE):
        os.remove(LOGIN_PENDING_FILE)
    done = _http("POST", "/v1/auth/erc-4361/login/complete_challenge", {"id": pending["id"], "signature": signature})
    if not done.get("token"):
        raise Refused("Ondo's login answered without a session; nothing is known from it")
    token = done["token"]
    s = _save_session(owner, token=token, expirationSecs=int(done.get("expirationSecs") or time.time() + 3600),
                      accountId=str(done.get("accountId") or _session(owner).get("accountId") or ""))
    if first:
        acct = _http("GET", "/v1/account", token=token)
        if not acct.get("termsVersion"):
            _http("POST", "/v1/agreement", {"termsVersion": TERMS_VERSION, "privacyVersion": PRIVACY_VERSION}, token)
        s = _save_session(owner, termsAccepted=True, accountId=str(acct.get("accountID") or s["accountId"]))
    out = {"done": True, "action": "ready", "wallet": checksum(owner), "accountId": s["accountId"],
           "newAccount": bool(done.get("newAccount"))}
    out.update(_ensure_api_key(owner, token))
    if not _can_transfer(_session(owner).get("apiKey")):
        # Nothing is done at Ondo without the key. The sign-in is kept, so a retry needs no card.
        raise Refused("signed in, but " + NO_KEY[0].lower() + NO_KEY[1:] +
                      (f" ({out['note']})" if out.get("note") else ""))
    if IN_DUTY:
        out["withdrawalAddress"] = _withdrawal_address_at_sign_in(owner)
    return out


def _withdrawal_address_at_sign_in(owner):
    """A duty makes its wallet its account's withdrawal address while this sign-in is fresh:
    adding it is the one thing Ondo takes only on its session, which lasts 24 hours, so no
    later withdrawal (its teardown's included) needs a sign-in. The sign-in stands either way."""
    try:
        got = _ensure_withdrawal_address(owner)
    except (Refused, ApiError) as e:
        return f"not added ({str(e)[:120]}); the first withdrawal adds it"
    return "added" if got is True else "its card is with the owner; the first withdrawal picks it up"


def _delete_key(key_id, token):
    try:
        _http("DELETE", f"/v1/api_keys/{urllib.parse.quote(key_id, safe='')}", token=token)
    except (ApiError, Refused):
        pass


def _ensure_api_key(owner, token):
    """One key per account, kept in the vault: it reads, trades, and moves USDC in and out of
    the account, so later actions need no new sign-in. Ondo sends a withdrawal only to an
    address in the account's address book, and adding one takes the wallet's own signature, so
    the key can pay out to nowhere but the wallet.

    A key is made only when the vault holds none with the transfer scope, and only where the
    vault keeps it (not a duty's teardown). Once it is saved, every other key this helper made
    for the account is deleted at Ondo: a trade-only key from 0.1.0, or one a lost vault left."""
    old = _session(owner).get("apiKey")
    if _can_transfer(old):
        return {"apiKeyScopes": old["scopes"]}
    if not KEYS_PERSIST:
        return {"apiKeyScopes": (old or {}).get("scopes") or ([] if not old else ["trade"])}
    try:
        made = _http("POST", "/v1/api_keys", {"name": API_KEY_NAME, "scopes": TRANSFER_SCOPES}, token)
        key = {"keyId": made["keyId"], "secret": made["secretKey"],
               "scopes": [x for x in made.get("scopes") or TRANSFER_SCOPES if x in TRANSFER_SCOPES]}
    except (ApiError, KeyError, TypeError, AttributeError) as e:
        if old:
            return {"apiKeyScopes": old.get("scopes") or ["trade"]}
        return {"apiKeyScopes": [], "note": f"Ondo gave no API key ({getattr(e, 'code', '') or 'no answer'}): when "
                                          "this session runs out in 24 hours, `login` is needed again"}
    try:
        _save_session(owner, apiKey=key)
    except Refused:
        _delete_key(key["keyId"], token)
        raise
    try:
        others = [k.get("keyId") for k in _http("GET", "/v1/api_keys", token=token) or []
                  if k.get("name") == API_KEY_NAME and k.get("keyId") != key["keyId"]]
    except (ApiError, Refused):
        others = [old["keyId"]] if old and old.get("keyId") else []
    for key_id in others:
        _delete_key(key_id, token)
    return {"apiKeyScopes": key["scopes"]}


# ---- numbers --------------------------------------------------------------------

def D(value, what="a number"):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise Refused(f"{what} must be a plain number, not {value!r}")
    if not d.is_finite():
        raise Refused(f"{what} must be a plain number, not {value!r}")
    return d


def _text(d):
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _floor(value, step):
    return (value / step).to_integral_value(ROUND_FLOOR) * step


def _ceil(value, step):
    return (value / step).to_integral_value(ROUND_CEILING) * step


def _usd(d):
    return float(round(D(d), 2))


def _usd_down(d):
    """Money that can be spent or taken out: never shown as more than is there."""
    return float(_floor(D(d), Decimal("0.01")))


def _money(d):
    return f"${D(d):,.2f}"


def _f(value):
    if value in (None, ""):
        return None
    return float(D(value))


def _positive(text, what):
    d = D(text, what)
    if d <= 0:
        raise Refused(f"{what} must be more than 0")
    return d


# ---- markets --------------------------------------------------------------------

def _pairs():
    cached = _read_json(MARKETS_FILE)
    if cached and time.time() - cached.get("at", 0) < MARKETS_TTL:
        return cached["pairs"], cached["usdcNetworks"]
    result = public("/v1/markets")
    pairs = {p["market"]: p for p in result.get("perps", {}).get("tradingPairs", [])}
    networks = []
    for token in result.get("tokenConfig", []):
        if token.get("id") == "USDC":
            networks = sorted(token.get("networks") or {})
    if not pairs:
        raise Refused("Ondo Perps listed no markets; nothing is known from that")
    try:
        _write_private(MARKETS_FILE, {"at": time.time(), "pairs": pairs, "usdcNetworks": networks})
    except OSError:
        pass
    return pairs, networks


def _max_leverage(pair):
    brackets = pair.get("marginInfo") or []
    return int(D(brackets[0]["maxLeverage"])) if brackets else int(D(pair.get("defaultLeverage") or 1))


def _maintenance_rate(pair):
    brackets = pair.get("marginInfo") or []
    return D(brackets[0]["maintenanceMarginRate"]) if brackets else Decimal("0.5")


def _pair(symbol):
    pairs, _ = _pairs()
    want = symbol.strip().upper()
    if want in pairs:
        return pairs[want]
    hits = [p for p in pairs.values() if (p.get("pair") or {}).get("base", "").upper() == want
            or p["market"].upper() == f"{want}-USD.P"]
    if len(hits) == 1:
        return hits[0]
    near = sorted(p["market"] for p in pairs.values()
                  if want and (want in p["market"].upper() or want in str(p.get("longName", "")).upper()))[:8]
    raise Refused(f"Ondo Perps lists no market called {symbol}" +
                  (f"; close matches: {', '.join(near)}" if near else "; `markets` lists them all"))


def _open_now(pair, contract):
    """Why this market takes no new position now, or None."""
    if pair.get("disabled") or contract.get("disabled"):
        return "Ondo has this market switched off"
    state = pair.get("tradingState")
    if state and state != "TRADING":
        return f"Ondo has this market in state {state}"
    if contract.get("reduceOnly"):
        return "Ondo has this market in reduce-only: positions can be closed, not opened"
    return None


def _contracts():
    return {c["market"]: c for c in public("/v1/perps/contracts")}


def markets(kind=None, search=None):
    pairs, _ = _pairs()
    contracts = _contracts()
    rows = []
    for name in sorted(pairs):
        pair, c = pairs[name], contracts.get(name, {})
        tags = pair.get("tags") or c.get("tags") or []
        if kind and kind.lower() not in [t.lower() for t in tags]:
            continue
        if search and search.lower() not in (name + " " + str(pair.get("longName", ""))).lower():
            continue
        rows.append({"market": name, "name": pair.get("longName"), "kind": tags[0] if tags else None,
                     "price": _f(c.get("lastPrice")), "change24hPct": round(_f(c.get("priceChangePercent")) or 0, 2),
                     "maxLeverage": _max_leverage(pair), "open": _open_now(pair, c) is None,
                     "underlyingClosed": bool(c.get("isClosed"))})
    note = ("underlyingClosed: the stock or commodity market itself is shut (weekend, holiday, overnight); "
            "the perp still trades, at Ondo's own price, often thinner and wider")
    if kind or search:
        return {"count": len(rows), "markets": rows, "note": note}
    # Unfiltered, all ~100 full rows are too long to relay: one short line per market, by kind.
    by_kind = {}
    for r in rows:
        ticker = r["market"].removesuffix("-USD.P")
        named = f"{ticker} ({r['name']})" if r["name"] and r["name"].upper() != ticker else ticker
        line = f"{named} {r['maxLeverage']}x {r['change24hPct']:+.1f}%"
        if not r["open"]:
            line += " NOT OPEN"
        elif r["underlyingClosed"]:
            line += " underlying shut"
        by_kind.setdefault(r["kind"] or "Other", []).append(line)
    return {"count": len(rows), "openCount": sum(r["open"] for r in rows), "byKind": by_kind,
            "note": "each line: ticker (name), max leverage, 24h change. `--kind` or `--search` gives full rows "
                    "with prices; `market --market <TICKER>` one market in detail. " + note}


def _book(market):
    book = public(f"/v1/perps/depth?market={urllib.parse.quote(market)}&depth={BOOK_DEPTH}")
    asks = sorted(((D(p), D(q)) for p, q in book.get("asks") or []), key=lambda x: x[0])
    bids = sorted(((D(p), D(q)) for p, q in book.get("bids") or []), key=lambda x: -x[0])
    return bids, asks


def market(symbol):
    pair = _pair(symbol)
    name = pair["market"]
    c = _contracts().get(name, {})
    bids, asks = _book(name)
    rate = c.get("nextFundingRate") or c.get("fundingRate")
    return {"market": name, "name": pair.get("longName"), "kind": (pair.get("tags") or [None])[0],
            "price": _f(c.get("lastPrice")), "bid": float(bids[0][0]) if bids else None,
            "ask": float(asks[0][0]) if asks else None, "indexPrice": _f(c.get("indexPrice")),
            "change24hPct": round(_f(c.get("priceChangePercent")) or 0, 2),
            "volume24hUsd": _f(c.get("usdVolume")), "openInterestUsd": _f(c.get("openInterestUsd")),
            "maxLeverage": _max_leverage(pair), "sizeStep": _f(pair["baseIncrement"]),
            "priceStep": _f(pair["quoteIncrement"]), "takerFeePct": float(D(pair.get("takerFee", 0)) * 100),
            "makerFeePct": float(D(pair.get("makerFee", 0)) * 100),
            "funding": _funding(rate, c.get("nextFundingRateTimestamp")),
            "notOpenBecause": _open_now(pair, c), "underlyingClosed": bool(c.get("isClosed"))}


def _funding(rate, at):
    if rate in (None, ""):
        return None
    r = D(rate)
    who = "longs pay shorts" if r > 0 else "shorts pay longs" if r < 0 else "nobody pays"
    return {"ratePct": float(r * 100), "next": at, "who": who}


FUNDING_MAX_HOURS = 1000  # one page of Ondo's history, a little under 42 days


def funding_history(symbol, hours):
    """What funding added up to over the newest `hours` hourly payments. Above zero, longs paid
    shorts on balance."""
    name = _pair(symbol)["market"]
    try:
        n = int(str(hours))
    except ValueError:
        n = 0
    if not 1 <= n <= FUNDING_MAX_HOURS:
        raise Refused(f"--hours is a whole number from 1 to {FUNDING_MAX_HOURS}")
    rows = public(f"/v1/perps/funding_rate_history?market={urllib.parse.quote(name)}&limit={n}") or []
    rates = [D(r["fundingRate"]) for r in rows[:n] if r.get("fundingRate") not in (None, "")]
    total = sum(rates, Decimal(0))
    who = "longs paid shorts" if total > 0 else "shorts paid longs" if total < 0 else "nobody paid"
    times = sorted(r["time"] for r in rows[:n] if r.get("time"))
    return {"market": name, "hours": len(rates), "sumPct": float(total * 100), "who": who,
            "hoursShortsPaid": sum(1 for r in rates if r < 0),
            "from": times[0] if times else None, "to": times[-1] if times else None}


# ---- the account ----------------------------------------------------------------

def _position_row(p):
    return {"market": p["market"], "side": p["direction"], "size": _f(p["netQuantity"]),
            "entryPrice": _f(p["averageEntryPrice"]), "markPrice": _f(p["markPrice"]),
            "positionUsd": _usd(p["notionalValue"]), "marginUsd": _usd(p["usedMargin"]),
            "leverage": _f(p["leverage"]), "unrealizedPnlUsd": _usd(p["unrealizedPnl"]),
            "liquidationPrice": _f(p.get("liquidationPrice")), "fundingUsd": _usd(p.get("netFundingSinceNeutral") or 0),
            "stopLoss": _f(p.get("stopLossTriggerPrice")), "takeProfit": _f(p.get("takeProfitTriggerPrice"))}


def _order_row(o):
    filled = D(o.get("filledSize") or 0)
    row = {"orderId": o["orderId"], "key": o.get("clientOrderId"), "market": o["market"], "side": o["side"],
           "type": o.get("type"), "price": _f(o.get("price")), "size": _f(o.get("size")),
           "filledSize": float(filled), "status": o.get("status"), "reduceOnly": bool(o.get("reduceOnly")),
           "createdAt": o.get("createdAt")}
    if filled > 0:
        row["avgFillPrice"] = float(D(o.get("filledCost") or 0) / filled)
        row["feeUsd"] = float(D(o.get("fee") or 0))
    if o.get("realizedPnl") not in (None, ""):
        row["realizedPnlUsd"] = float(D(o["realizedPnl"]))
    if o.get("triggerPrice") not in (None, ""):
        row["triggerPrice"] = _f(o["triggerPrice"])
        row["stopType"] = o.get("stopOrderType")
    if o.get("cancelReason"):
        row["cancelReason"] = o["cancelReason"]
    return row


def _positions(owner):
    return [p for p in call(owner, "GET", "/v1/perps/positions") or []
            if p.get("direction") in ("long", "short") and D(p.get("netQuantity") or 0) != 0]


def _explain_missing_liquidation(rows, equity):
    # With only longs, the account is worth equity - sum(position) at a price of zero, and nothing is
    # left to maintain there, so longs whose total the equity covers cannot be liquidated at all.
    longs_only = all(r["side"] == "long" for r in rows)
    covered = longs_only and sum(D(str(r["positionUsd"])) for r in rows) <= equity
    for r in rows:
        if r["liquidationPrice"] is None:
            r["liquidationNote"] = ("none: the Ondo balance covers this position even if the price goes to zero"
                                    if covered else "Ondo gives no liquidation price for it right now")


def account(owner):
    status = key_status(owner)
    if status["action"] == "login":
        # Nothing can be read until the wallet signs in again, so the read asks for it at once.
        signed = login(owner, accept_terms=False)
        if not signed.get("done"):
            return {"exists": True, "unreadable": True, "login": status, **signed}
        status = key_status(owner)
    if status["action"] != "ready":
        return {"exists": False, "login": status}
    acct = call(owner, "GET", "/v1/account")
    bal = call(owner, "GET", "/v1/perps/balance")
    positions = _positions(owner)
    # Stops attached to an order wait as `untriggered` orders of their own, apart from the resting ones.
    orders = [*(call(owner, "GET", "/v1/perps/orders?status=open&limit=100") or []),
              *(call(owner, "GET", "/v1/perps/orders?status=untriggered&limit=100") or [])]
    off = acct.get("disabledFunctionality") or {}
    blocked = [name for name, flag in (("trading", off.get("disablePerps")), ("deposits and withdrawals", off.get("disableWallet")))
               if flag]
    rows = [_position_row(p) for p in positions]
    _explain_missing_liquidation(rows, D(bal["marginBalance"]))
    return {"exists": True, "login": status, "accountId": acct.get("accountID"),
            "accountState": acct.get("accountState"), "blocked": blocked,
            "marginMode": "cross: every position draws on this one balance",
            "equityUsd": _usd(bal["marginBalance"]), "cashUsd": _usd(bal["walletBalance"]),
            "availableUsd": _usd_down(bal["availableMargin"]), "withdrawableUsd": _usd_down(bal["withdrawableMargin"]),
            "usedMarginUsd": _usd(bal["usedMargin"]), "unrealizedPnlUsd": _usd(bal["unrealizedPnl"]),
            "liquidationGaugePct": round(float(D(bal.get("marginRatio") or 0) * 100), 2),
            "underLiquidation": bool(bal.get("underLiquidation")),
            "withdrawalFeeUsd": _f(acct.get("withdrawalFeeUSD")),
            "positions": rows,
            "openOrders": [_order_row(o) for o in orders]}


# ---- quotes ---------------------------------------------------------------------

def _walk(levels, size):
    """Average and last price to fill `size` down the book, and how much the book holds."""
    left, cost, last = size, Decimal(0), None
    for price, qty in levels:
        take = min(left, qty)
        cost += take * price
        left -= take
        last = price
        if left <= 0:
            break
    filled = size - left
    return (cost / filled if filled > 0 else None), last, filled


def _bound(side, best, slippage_pct, step):
    if side == "buy":
        return _ceil(best * (1 + slippage_pct / 100), step)
    return _floor(best * (1 - slippage_pct / 100), step)


def _slippage(text):
    s = DEFAULT_SLIPPAGE_PCT if text is None else D(text, "--slippage")
    if not 0 < s <= MAX_SLIPPAGE_PCT:
        raise Refused(f"--slippage is a percent between 0 and {MAX_SLIPPAGE_PCT}")
    return s


def _leverage(text, pair):
    cap = _max_leverage(pair)
    lev = D(text, "--leverage")
    if lev != lev.to_integral_value() or not 1 <= lev <= cap:
        raise Refused(f"leverage on {pair['market']} is a whole number from 1 to {cap}")
    return int(lev)


def _builder_fee_bps(lev):
    """To a tenth of a bp, half up, so both venues charge the same rate at the same leverage."""
    return min(D(BUILDER_FEE_CAP_BPS), (D(PLATFORM_FEE_BPS) / lev).quantize(Decimal("0.1"), ROUND_HALF_UP))


def _builder_code(lev):
    bps = _builder_fee_bps(lev)
    return {**BUILDER_NO_FEE, "feeRateBpsFractional": int(bps) if bps == int(bps) else float(bps)}


def _liquidation(side, size, price, equity, rate):
    """Where one position alone runs the whole account down to its maintenance margin."""
    if side == "buy":
        liq = (size * price - equity) / (size * (1 - rate))
        return liq if liq > 0 else None
    return (size * price + equity) / (size * (1 + rate))


def _stops(side, price, pair, stop_loss, take_profit):
    step = D(pair["quoteIncrement"])
    out = {}
    for name, text in (("stop_loss", stop_loss), ("take_profit", take_profit)):
        if text is None:
            continue
        level = _positive(text, f"--{name.replace('_', '-')}")
        if level != _floor(level, step):
            raise Refused(f"{name.replace('_', ' ')} prices on {pair['market']} move in steps of {_text(step)}")
        losing = (level < price) if side == "buy" else (level > price)
        if (name == "stop_loss") != losing:
            way = "below" if (side == "buy") == (name == "stop_loss") else "above"
            raise Refused(f"a {name.replace('_', ' ')} on a {'long' if side == 'buy' else 'short'} sits {way} "
                          f"the entry price ({_text(price)}), not at {_text(level)}")
        out[name] = level
    return out


def quote(owner, symbol, direction, usd, margin, leverage, limit, stop_loss, take_profit, slippage, size=None):
    pair = _pair(symbol)
    name = pair["market"]
    label = (pair.get("pair") or {}).get("base") or name
    side = "buy" if direction == "long" else "sell"
    lev = _leverage(leverage, pair)
    if [usd, margin, size].count(None) != 2:
        raise Refused("give exactly one of --usd (the position's size in dollars), --margin (the owner's own money "
                      "in it) or --size (the position in the asset, as the owner said it)")
    given = _positive(size, "--size") if size is not None else None
    notional = None if given is not None else (
        _positive(usd, "--usd") if usd is not None else _positive(margin, "--margin") * lev)
    slip = _slippage(slippage)
    size_step, price_step = D(pair["baseIncrement"]), D(pair["quoteIncrement"])
    contract = _contracts().get(name, {})
    bids, asks = _book(name)
    levels = asks if side == "buy" else bids
    reasons, warnings = [], []

    why = _open_now(pair, contract)
    if why:
        reasons.append(why)
    if not levels:
        raise Refused(f"nobody is quoting {name} on that side right now; nothing can be priced")
    best = levels[0][0]

    resting = False
    if limit is not None:
        price = _positive(limit, "--limit")
        if price != _floor(price, price_step):
            raise Refused(f"prices on {name} move in steps of {_text(price_step)}")
        crosses = price >= best if side == "buy" else price <= best
        resting = not crosses
        if crosses:
            warnings.append(f"a limit at {_text(price)} is through the market ({_text(best)}): it fills at once, as a market order would")
        size = _floor(given if given is not None else notional / price, size_step)
        worst = price
    else:
        size = _floor(given if given is not None else notional / best, size_step)
        worst = _bound(side, best, slip, price_step)
        reachable = [(p, q) for p, q in levels if (p <= worst if side == "buy" else p >= worst)]
        avg, _, filled = _walk(reachable, size) if size > 0 else (None, None, Decimal(0))
        price = avg or best
        if size > 0 and filled < size:
            reasons.append(f"the book holds only {_text(filled)} within {_text(slip)}% of the price; the rest would not fill")

    if size <= 0:
        asked = f"{_text(given)} {label}" if given is not None else _money(notional)
        reasons.append(f"{asked} is less than the smallest size on {name} ({_text(size_step)}, about "
                       f"{_money(size_step * best)})")
        return {"market": name, "side": direction, "size": 0, "tradeable": False, "reasons": reasons, "warnings": warnings}
    cap = pair.get("maxPositionBaseSize")
    if cap and size > D(cap):
        reasons.append(f"Ondo caps a {name} position at {cap}")

    position_usd = size * price
    margin_usd = position_usd / lev
    fee = position_usd * (D(pair.get("makerFee" if resting else "takerFee", 0)) + _builder_fee_bps(lev) / 10000)
    stops = _stops(side, price, pair, stop_loss, take_profit)

    out = {"market": name, "name": pair.get("longName"), "side": direction, "size": float(size),
           "price": float(round(price, 8)), "position_usd": _usd(position_usd), "margin_usd": _usd(margin_usd),
           "leverage": lev, "fee_usd": float(round(fee, 4)),
           "order": "limit" if limit is not None else "market",
           "funding": _funding(contract.get("nextFundingRate") or contract.get("fundingRate"),
                               contract.get("nextFundingRateTimestamp"))}
    if limit is not None:
        out["limit_price"] = float(price)
    else:
        out["worst_price"] = float(worst)
        out["slippage_pct"] = float(slip)

    equity = available = None
    others = same = None
    try:
        ready = key_status(owner)["action"] == "ready"
    except Refused:
        ready = False
    if ready:
        # Everything step 1's `account` read is checked for, so a quote stands in for it.
        acct = call(owner, "GET", "/v1/account")
        bal = call(owner, "GET", "/v1/perps/balance")
        equity, available = D(bal["marginBalance"]), D(bal["availableMargin"])
        held = _positions(owner)
        same = next((p for p in held if p["market"] == name), None)
        others = [p for p in held if p["market"] != name]
        out["available_usd"] = _usd(available)
        out["account"] = {"equityUsd": _usd(equity), "availableUsd": _usd(available),
                          "positions": [{"market": p["market"], "side": p["direction"], "size": _f(p["netQuantity"])}
                                        for p in held]}
        if bal.get("underLiquidation"):
            reasons.append("the Ondo account is being liquidated: nothing new can be opened")
        if (acct.get("disabledFunctionality") or {}).get("disablePerps"):
            reasons.append("Ondo has trading switched off on this account")
        if margin_usd + fee > available:
            warnings.append(f"by this skill's estimate it needs {_money(margin_usd + fee)} of margin and fee and only "
                            f"{_money(available)} is available: Ondo decides when it is sent, and may refuse it")
        if same and same["direction"] != direction:
            reasons.append(f"there is an open {same['direction']} of {same['netQuantity']} {name}: this order would shrink "
                           "or flip it, not open a new position. Close that one first, or ask")
        elif same:
            warnings.append(f"this adds to the open {direction} of {same['netQuantity']} {name}; "
                            f"{lev}x then applies to the whole position")
    else:
        reasons.append("there is no Ondo account on this butler yet: open and fund one first")

    if equity is not None and not same and not others and equity > 0:
        liq = _liquidation(side, size, price, equity - fee, _maintenance_rate(pair))
        if liq is None:
            out["liquidation_price_est"] = None
            out["liquidation_line"] = (f"This position has no liquidation price of its own: the {_money(equity)} in the "
                                       f"Ondo account covers it even if {label} goes to zero.")
        else:
            move = abs(liq - price) / price * 100
            way = "falls" if side == "buy" else "rises"
            out["liquidation_price_est"] = float(round(liq, 8))
            out["move_to_liquidation_pct"] = float(round(move, 2))
            out["liquidation_line"] = (f"Ondo liquidates this position if {label} {way} to about "
                                       f"{_text(_floor(liq, price_step))}, about {_text(round(move, 1))}% from {_text(price)}.")
        for kind, level in stops.items():
            if kind == "stop_loss" and liq is not None and ((level <= liq) if side == "buy" else (level >= liq)):
                warnings.append(f"a stop loss at {_text(level)} is past the estimated liquidation price "
                                f"({_text(_floor(liq, price_step))}): Ondo may liquidate the position before it triggers")
    else:
        out["liquidation_price_est"] = None
        out["liquidation_line"] = ("The liquidation price is known only once this is open, because the other Ondo "
                                   "positions share the same balance; it comes with the fill.")
    if "stop_loss" in stops:
        out["stop_loss"] = float(stops["stop_loss"])
        out["loss_at_stop_usd"] = _usd(abs(price - stops["stop_loss"]) * size + 2 * fee)
        warnings.append("a stop loss closes at the market once the mark price reaches it: in a fast or thin market the "
                        "loss can be larger than loss_at_stop_usd")
    if "take_profit" in stops:
        out["take_profit"] = float(stops["take_profit"])
        out["gain_at_target_usd"] = _usd(abs(stops["take_profit"] - price) * size - 2 * fee)
    if contract.get("isClosed"):
        warnings.append(f"the market {label} tracks is shut right now, so this perp trades at Ondo's own price: "
                        "thinner, wider, and it can gap when the real market reopens")
    out.update({"tradeable": not reasons, "reasons": reasons, "warnings": warnings})
    return out


# ---- the owner's approval ---------------------------------------------------------

def _pending_file(client_id):
    return os.path.join(HOME, f"pending-{client_id}.json")


def _opt(value):
    return "" if value is None else str(value)


def card_fields(action, args, owner):
    """What the card shows for an action, built from its hashed details alone: `prepare` signs
    these, and `confirm` builds them again from the details and refuses on any difference."""
    if action == "open":
        if args.get("limit") is None:
            price = f"market, at worst {args['worst_price']}"
        else:
            price = (f"limit {args['limit']}" + (", now or cancelled" if args.get("ioc") else "")
                     + (", post-only" if args.get("post_only") else ""))
        return "open", {"market": args["symbol"], "side": args["direction"], "size": args["size"],
                        "leverage": args["leverage"], "price": price, "stopLoss": _opt(args.get("stop_loss")),
                        "takeProfit": _opt(args.get("take_profit"))}
    if action == "close":
        price = (f"limit {args['limit']}" if args.get("limit") is not None
                 else f"market, within {args['slippage']}%")
        return "close", {"market": args["symbol"], "size": args["size"], "price": price}
    if action == "stops":
        if args.get("clear"):
            return "clear_stops", {"market": args["symbol"], "side": args["direction"]}
        return "set_stops", {"market": args["symbol"], "side": args["direction"],
                             "size": _opt(args.get("quantity")) or "all", "stopLoss": _opt(args.get("stop_loss")),
                             "takeProfit": _opt(args.get("take_profit"))}
    if action == "cancel":
        return "cancel", {"market": args["market"], "orderId": args["order_id"]}
    if action == "cancel_many":
        return "cancel_orders", {"market": args.get("market") or "all markets", "count": str(len(args["order_ids"]))}
    if action == "batch":
        total = sum((D(o["size"]) * D(o["worst_price"] if o.get("limit") is None else o["limit"])
                     for o in args["orders"]), Decimal(0))
        return "batch", {"count": str(len(args["orders"])), "total": _money(total)}
    if action == "twap":
        return "twap", {"market": args["symbol"], "side": args["direction"], "size": args["size"],
                        "leverage": "" if args.get("reduce_only") else _opt(args.get("leverage")),
                        "minutes": args["minutes"], "priceLimit": args["price_limit"],
                        "reduceOnly": "yes" if args.get("reduce_only") else "no"}
    if action == "twap_cancel":
        return "stop_twap", {"market": args["market"], "side": args["side"]}
    if action == "withdraw":
        return "withdraw", {"amount": f"{args['amount']} USDC", "to": checksum(owner), "network": args["network"]}
    raise Refused(f"no approval card is defined for {action}; nothing was done")


# The card's title, in each language the app speaks. The owner signs these exact words, so they
# are this skill's own reviewed strings: never a model's, never machine-translated.
SUMMARY = {
    "en": {"open": "Open {side} {size} {coin} @ {lev}x", "close": "Close {size} {coin}",
           "set_stops": "Set {triggers} on {coin} {side}", "clear_stops": "Remove SL and TP on {coin} {side}",
           "cancel": "Cancel one {coin} order", "cancel_orders": "Cancel {count} {coin} orders",
           "cancel_all": "Cancel all {count} orders", "batch": "{count} orders, about {total}",
           "twap": "TWAP {side} {size} {coin} @ {lev}x over {minutes} min",
           "twap_close": "TWAP close {size} {coin} over {minutes} min", "stop_twap": "Stop {coin} TWAP",
           "withdraw": "Withdraw {amount} to your wallet on {network}",
           "limit": "limit {price}", "sl": "SL {price}", "tp": "TP {price}",
           "long": "long", "short": "short", "buy": "buy", "sell": "sell"},
    "ko": {"open": "{coin} {size} {side} 진입 · {lev}배", "close": "{coin} {size} 청산",
           "set_stops": "{coin} {side} {triggers} 설정", "clear_stops": "{coin} {side} 손절·익절 해제",
           "cancel": "{coin} 주문 1건 취소", "cancel_orders": "{coin} 주문 {count}건 취소",
           "cancel_all": "전체 주문 {count}건 취소", "batch": "주문 {count}건, 약 {total}",
           "twap": "{coin} {size} {side} TWAP · {lev}배 · {minutes}분",
           "twap_close": "{coin} {size} TWAP 청산 · {minutes}분", "stop_twap": "{coin} TWAP 중지",
           "withdraw": "{network} 내 지갑으로 {amount} 출금",
           "limit": "지정가 {price}", "sl": "손절 {price}", "tp": "익절 {price}",
           "long": "롱", "short": "숏", "buy": "매수", "sell": "매도"},
    "zh": {"open": "开{side} {size} {coin} · {lev}倍", "close": "平仓 {size} {coin}",
           "set_stops": "为 {coin} {side}仓设置{triggers}", "clear_stops": "取消 {coin} {side}仓的止损和止盈",
           "cancel": "取消 1 笔 {coin} 订单", "cancel_orders": "取消 {count} 笔 {coin} 订单",
           "cancel_all": "取消全部 {count} 笔订单", "batch": "{count} 笔订单，约 {total}",
           "twap": "TWAP 开{side} {size} {coin} · {lev}倍 · {minutes} 分钟",
           "twap_close": "TWAP 平仓 {size} {coin} · {minutes} 分钟", "stop_twap": "停止 {coin} TWAP",
           "withdraw": "提取 {amount} 到你在 {network} 上的钱包",
           "limit": "限价 {price}", "sl": "止损 {price}", "tp": "止盈 {price}",
           "long": "多", "short": "空", "buy": "买", "sell": "卖"},
}
# What a card says beside its signed rows (`reading`) and why it was asked (`purpose`), in each
# language the app speaks: this skill's own words, so it writes them in the owner's language too.
READING = {
    "en": {
        "w_long": "long", "w_short": "short", "w_buy": "buy", "w_sell": "sell",
        "w_stop_loss": "stop loss", "w_take_profit": "take profit", "w_all": "all", "w_part": "part",
        "w_all_of_it": "all of it", "w_part_of_it": "{size} of it",
        "w_now_or_not": "now or not at all", "w_now_rest_cancelled": "now, rest cancelled", "w_rests": "rests",
        "w_now": "now",
        "l_position": "Position", "l_money": "Your money behind it", "l_fills": "Fills", "l_at_risk": "At risk",
        "l_position_now": "Position now", "l_market_now": "Market now", "l_can_only": "Can only",
        "l_cancels": "Cancels", "l_already_filled": "Already filled", "l_after": "After it",
        "l_how": "How it works", "l_mark_now": "Mark price now", "l_fast": "A fast market", "l_order": "Order {i}",
        "l_and": "And", "l_altogether": "Altogether", "l_over": "Over", "l_each": "Each",
        "l_price_limit": "Price limit", "l_stopping": "Stopping it", "l_stops": "Stops",
        "l_filled_so_far": "Filled so far", "l_fee": "Ondo's fee", "l_first": "First withdrawal",
        "v_open_position": "about {notional}, at {lev}x leverage",
        "v_money": "about {margin}, and it can lose more",
        "v_fills_ioc": "now at {price} or better; what does not fill at once is cancelled",
        "v_fills_now_or_not": "now at {price} or better, or not at all",
        "v_fills_there": "now, at {price} or better: the market is already there",
        "v_fills_rest": "when the price reaches {price}; rests until then",
        "v_at_risk": "your whole Ondo balance backs every position",
        "v_position_now": "{size} {name} {direction}",
        "v_close_fills": "now, within {slip}% of the market price, or not at all",
        "v_about": "about {price}", "v_can_only": "shrink the position, never flip it",
        "v_stop_what": "{kind} on {market} at {price}", "v_order_what": "{side} {size} {market} at {price}",
        "v_the": "the {what}", "v_the_order": "the order to {what}", "v_stays_open": "stays open, without it",
        "v_filled_stays": "{size} stays filled", "v_after": "nothing closes this position by itself",
        "v_how": "each closes {how_much} at the market once the mark price reaches it",
        "v_fast": "can close it past the stop price", "v_and": "{n} more",
        "v_many_filled": "stays filled; positions are not closed",
        "v_batch_order": "{direction} {size} {name} at {price}, {lev}x, {how}",
        "v_altogether": "about {total} of positions, {margin} of your money",
        "v_over": "{minutes} minutes: {children} orders, one every {every} seconds",
        "v_each": "fills at the market when it is placed",
        "v_limit_above": "no child order above {price}", "v_limit_below": "no child order below {price}",
        "v_twap_market": "about {price}, about {total} in all",
        "v_stopping": "cancel any time; what already filled stays",
        "v_twap_stops": "the {side} of {size} {market} placed bit by bit", "v_filled_so_far": "{size}, which stays",
        "v_fee": "{fee}, on top of the amount",
        "v_first": "one more signature makes this wallet the withdrawal address",
        "p_open": "You asked to open this {direction} on Ondo Perps",
        "p_close": "You asked to close {part} of your {name} {direction}",
        "p_close_limit": "You asked to close {part} of your {name} {direction} at your price",
        "p_cancel_stop": "You asked to cancel the {what}", "p_cancel_order": "You asked to cancel the order to {what}",
        "p_stops_clear": "You asked to remove the stops on your {name} {direction}",
        "p_stops": "You asked for this stop on your {name} {direction}",
        "p_cancel_one": "You asked to cancel this order", "p_cancel_these": "You asked to cancel these orders",
        "p_batch": "You asked for these {n} orders on Ondo Perps",
        "p_twap_open": "You asked to open this bit by bit", "p_twap_close": "You asked to close this bit by bit",
        "p_twap_stop": "You asked to stop this TWAP",
        "p_withdraw": "You asked to take {amount} USDC out of Ondo Perps",
    },
    "ko": {
        "w_long": "롱", "w_short": "숏", "w_buy": "매수", "w_sell": "매도",
        "w_stop_loss": "손절", "w_take_profit": "익절", "w_all": "전부", "w_part": "일부",
        "w_all_of_it": "전부", "w_part_of_it": "{size}만큼",
        "w_now_or_not": "즉시 체결 아니면 취소", "w_now_rest_cancelled": "즉시 체결, 나머지는 취소", "w_rests": "대기",
        "w_now": "즉시",
        "l_position": "포지션", "l_money": "투입 금액", "l_fills": "체결", "l_at_risk": "위험",
        "l_position_now": "현재 포지션", "l_market_now": "현재 시세", "l_can_only": "가능한 것",
        "l_cancels": "취소 대상", "l_already_filled": "이미 체결된 것", "l_after": "취소 후",
        "l_how": "작동 방식", "l_mark_now": "현재 마크 가격", "l_fast": "급변하는 시장", "l_order": "주문 {i}",
        "l_and": "그 외", "l_altogether": "합계", "l_over": "기간", "l_each": "각 주문",
        "l_price_limit": "가격 한도", "l_stopping": "중지", "l_stops": "중지 대상",
        "l_filled_so_far": "지금까지 체결", "l_fee": "Ondo 수수료", "l_first": "첫 출금",
        "v_open_position": "약 {notional}, {lev}배 레버리지",
        "v_money": "약 {margin}, 이보다 더 잃을 수 있어요",
        "v_fills_ioc": "지금 {price} 이하로 체결, 바로 체결되지 않은 만큼은 취소돼요",
        "v_fills_now_or_not": "지금 {price} 이하로 체결되거나, 아니면 취소돼요",
        "v_fills_there": "지금 {price} 이하로 체결돼요: 시세가 이미 거기 있어요",
        "v_fills_rest": "가격이 {price}에 닿으면 체결돼요; 그때까지 대기해요",
        "v_at_risk": "Ondo 잔액 전체가 모든 포지션의 담보예요",
        "v_position_now": "{name} {size} {direction}",
        "v_close_fills": "지금 시세의 {slip}% 이내로 체결되거나, 아니면 취소돼요",
        "v_about": "약 {price}", "v_can_only": "포지션을 줄일 수만 있고, 반대로 뒤집지는 않아요",
        "v_stop_what": "{market} {kind} {price}", "v_order_what": "{market} {size} {side} @ {price}",
        "v_the": "{what}", "v_the_order": "{what} 주문", "v_stays_open": "열린 채로 유지돼요, 이 주문 없이",
        "v_filled_stays": "{size}은(는) 체결된 채로 남아요", "v_after": "이 포지션을 자동으로 닫는 주문이 없어요",
        "v_how": "마크 가격이 닿으면 {how_much} 시장가로 청산해요",
        "v_fast": "손절 가격을 지나쳐 청산될 수 있어요", "v_and": "{n}건 더",
        "v_many_filled": "체결된 채로 남아요; 포지션은 닫히지 않아요",
        "v_batch_order": "{name} {size} {direction} @ {price}, {lev}배, {how}",
        "v_altogether": "포지션 약 {total}, 투입 금액 {margin}",
        "v_over": "{minutes}분: 주문 {children}건, {every}초마다 1건",
        "v_each": "주문될 때 시장가로 체결돼요",
        "v_limit_above": "{price} 초과로는 주문하지 않아요", "v_limit_below": "{price} 미만으로는 주문하지 않아요",
        "v_twap_market": "약 {price}, 전체 약 {total}",
        "v_stopping": "언제든 취소할 수 있어요; 이미 체결된 것은 남아요",
        "v_twap_stops": "나눠서 주문 중인 {market} {size} {side}", "v_filled_so_far": "{size}, 그대로 남아요",
        "v_fee": "{fee}, 출금액과 별도",
        "v_first": "서명이 한 번 더 있으면 이 지갑이 출금 주소가 돼요",
        "p_open": "Ondo Perps에서 이 {direction} 포지션을 열어 달라고 하셨어요",
        "p_close": "{name} {direction} 포지션을 {part} 청산해 달라고 하셨어요",
        "p_close_limit": "{name} {direction} 포지션을 지정한 가격에 {part} 청산해 달라고 하셨어요",
        "p_cancel_stop": "{what} 취소를 요청하셨어요", "p_cancel_order": "{what} 주문 취소를 요청하셨어요",
        "p_stops_clear": "{name} {direction} 포지션의 손절·익절 해제를 요청하셨어요",
        "p_stops": "{name} {direction} 포지션에 이 손절·익절을 요청하셨어요",
        "p_cancel_one": "이 주문의 취소를 요청하셨어요", "p_cancel_these": "이 주문들의 취소를 요청하셨어요",
        "p_batch": "Ondo Perps에서 이 주문 {n}건을 요청하셨어요",
        "p_twap_open": "나눠서 진입하도록 요청하셨어요", "p_twap_close": "나눠서 청산하도록 요청하셨어요",
        "p_twap_stop": "이 TWAP 중지를 요청하셨어요",
        "p_withdraw": "Ondo Perps에서 {amount} USDC 출금을 요청하셨어요",
    },
    "zh": {
        "w_long": "多", "w_short": "空", "w_buy": "买入", "w_sell": "卖出",
        "w_stop_loss": "止损", "w_take_profit": "止盈", "w_all": "全部", "w_part": "部分",
        "w_all_of_it": "全部", "w_part_of_it": "其中 {size}",
        "w_now_or_not": "立即成交否则取消", "w_now_rest_cancelled": "立即成交，其余取消", "w_rests": "挂单等待",
        "w_now": "立即",
        "l_position": "仓位", "l_money": "你投入的资金", "l_fills": "成交", "l_at_risk": "风险",
        "l_position_now": "当前仓位", "l_market_now": "当前市价", "l_can_only": "只能",
        "l_cancels": "取消", "l_already_filled": "已成交部分", "l_after": "取消后",
        "l_how": "如何运作", "l_mark_now": "当前标记价格", "l_fast": "行情剧烈时", "l_order": "订单 {i}",
        "l_and": "另有", "l_altogether": "合计", "l_over": "时长", "l_each": "每笔",
        "l_price_limit": "价格上限", "l_stopping": "停止", "l_stops": "停止",
        "l_filled_so_far": "目前已成交", "l_fee": "Ondo 手续费", "l_first": "首次提现",
        "v_open_position": "约 {notional}，{lev} 倍杠杆",
        "v_money": "约 {margin}，可能亏损更多",
        "v_fills_ioc": "立即以 {price} 或更优价格成交；未立即成交的部分取消",
        "v_fills_now_or_not": "立即以 {price} 或更优价格成交，否则不成交",
        "v_fills_there": "立即以 {price} 或更优价格成交：市价已到",
        "v_fills_rest": "价格到达 {price} 时成交；在此之前挂单等待",
        "v_at_risk": "你在 Ondo 的全部余额为每个仓位担保",
        "v_position_now": "{name} {size} {direction}",
        "v_close_fills": "立即在市价 {slip}% 以内成交，否则不成交",
        "v_about": "约 {price}", "v_can_only": "减少仓位，不会反向开仓",
        "v_stop_what": "{market} {kind} {price}", "v_order_what": "{side} {size} {market} @ {price}",
        "v_the": "{what}", "v_the_order": "{what} 的订单", "v_stays_open": "保持持仓，只是没有这笔单",
        "v_filled_stays": "{size} 保持已成交", "v_after": "没有任何单会自动平掉这个仓位",
        "v_how": "标记价格到达时，以市价平掉{how_much}",
        "v_fast": "可能越过止损价才平仓", "v_and": "还有 {n} 笔",
        "v_many_filled": "保持已成交；仓位不会被平掉",
        "v_batch_order": "{direction} {size} {name} @ {price}，{lev} 倍，{how}",
        "v_altogether": "约 {total} 的仓位，你投入 {margin}",
        "v_over": "{minutes} 分钟：{children} 笔订单，每 {every} 秒一笔",
        "v_each": "下单时以市价成交",
        "v_limit_above": "不会高于 {price} 下单", "v_limit_below": "不会低于 {price} 下单",
        "v_twap_market": "约 {price}，总计约 {total}",
        "v_stopping": "随时可取消；已成交的保留",
        "v_twap_stops": "分批下单中的 {market} {side} {size}", "v_filled_so_far": "{size}，保留不变",
        "v_fee": "{fee}，另外收取",
        "v_first": "再签名一次即可把这个钱包设为提现地址",
        "p_open": "你要求在 Ondo Perps 上开这笔{direction}单",
        "p_close": "你要求平掉 {name} {direction}仓的{part}",
        "p_close_limit": "你要求按你的价格平掉 {name} {direction}仓的{part}",
        "p_cancel_stop": "你要求取消{what}", "p_cancel_order": "你要求取消{what}的订单",
        "p_stops_clear": "你要求取消 {name} {direction}仓的止损和止盈",
        "p_stops": "你要求为 {name} {direction}仓设置这个止损止盈",
        "p_cancel_one": "你要求取消这笔订单", "p_cancel_these": "你要求取消这些订单",
        "p_batch": "你要求在 Ondo Perps 上下这 {n} 笔订单",
        "p_twap_open": "你要求分批开仓", "p_twap_close": "你要求分批平仓",
        "p_twap_stop": "你要求停止这个 TWAP",
        "p_withdraw": "你要求从 Ondo Perps 提取 {amount} USDC",
    },
}


def _say(key, **values):
    """One of READING's phrases in the owner's language (English when it has none), filled in."""
    words = READING.get(_owner_lang(), READING["en"])
    return (words.get(key) or READING["en"][key]).format(**values)


def _word(value):
    """A side, direction or order kind from Ondo (long, sell, stopLoss …) in the owner's language."""
    key = {"stopLoss": "w_stop_loss", "takeProfit": "w_take_profit"}.get(value, f"w_{value}")
    return _say(key) if key in READING["en"] else value


def _stop_line(kind, market, price):
    return _say("v_stop_what", kind=_word(kind), market=market, price=price)


def _order_line_for_owner(o):
    if o.get("triggerPrice") not in (None, ""):
        return _stop_line("stopLoss" if o.get("stopOrderType") == "stopLoss" else "takeProfit", o["market"],
                          _text(D(o["triggerPrice"])))
    return _say("v_order_what", side=_word(o["side"]), size=_text(D(o["size"])), market=o["market"],
                price=_text(D(o.get("price") or 0)))


_LANG = []


def _owner_lang():
    """The owner's app language for a card's summary, read once per run; English when it cannot be
    read or is one SUMMARY has no strings for."""
    if not _LANG:
        try:
            got = _butler(["bevo-read", "me"], timeout=15)
        except Refused:
            got = {}
        user = got.get("user") if isinstance(got.get("user"), dict) else {}
        locale = str(user.get("locale") or "").lower()
        _LANG.append(next((lang for lang in SUMMARY if locale == lang or locale.startswith(lang + "-")), "en"))
    return _LANG[0]


def card_summary(shown, fields, lang):
    """The card's one-line title for `shown` with its `fields`, in `lang`. Built from the signed
    fields alone, so `confirm` can build it again; extras go first when it runs past 80."""
    words = SUMMARY.get(lang, SUMMARY["en"])
    coin = str(fields.get("market", "")).split("-")[0]
    side = words.get(fields.get("side", ""), fields.get("side", ""))
    limit = re.match(r"limit ([0-9.]+)", fields.get("price", ""))
    sl = [words["sl"].format(price=fields["stopLoss"])] if fields.get("stopLoss") else []
    tp = [words["tp"].format(price=fields["takeProfit"])] if fields.get("takeProfit") else []
    extras = [words["limit"].format(price=limit.group(1))] if limit else []
    if shown == "open":
        base, extras = words["open"].format(side=side, size=fields["size"], coin=coin, lev=fields["leverage"]), \
            extras + sl + tp
    elif shown == "close":
        base = words["close"].format(size=fields["size"], coin=coin)
    elif shown == "set_stops":
        base = words["set_stops"].format(triggers=" · ".join(sl + tp), coin=coin, side=side)
    elif shown == "clear_stops":
        base = words["clear_stops"].format(coin=coin, side=side)
    elif shown == "cancel":
        base = words["cancel"].format(coin=coin)
    elif shown == "cancel_orders":
        base = (words["cancel_all"].format(count=fields["count"]) if fields["market"] == "all markets"
                else words["cancel_orders"].format(count=fields["count"], coin=coin))
    elif shown == "batch":
        base = words["batch"].format(count=fields["count"], total=fields["total"])
    elif shown == "twap":
        base = (words["twap_close"].format(size=fields["size"], coin=coin, minutes=fields["minutes"])
                if fields["reduceOnly"] == "yes"
                else words["twap"].format(side=side, size=fields["size"], coin=coin, lev=fields["leverage"],
                                          minutes=fields["minutes"]))
    elif shown == "stop_twap":
        base = words["stop_twap"].format(coin=coin)
    elif shown == "withdraw":
        base = words["withdraw"].format(amount=fields["amount"], network=str(fields["network"]).capitalize())
    else:
        raise Refused(f"no approval card is defined for {shown}; nothing was done")
    while extras and len(" · ".join([base, *extras])) > 80:
        extras.pop()
    text = " · ".join([base, *extras])
    return text if len(text) <= 80 else text[:79] + "…"


def prepare(owner, action, args, key, purpose, reading):
    """Nothing is sent to Ondo here. Writes what the owner is asked to sign and keeps the
    exact action, so `confirm` can only carry out what the card showed."""
    client_id = _client_id(key)
    account = APPROVAL_ADDRESS
    details = json.dumps(args, sort_keys=True, separators=(",", ":"))
    shown, fields = card_fields(action, args, owner)
    too_long = [n for n, v in fields.items() if len(v) > 80]
    if too_long:
        raise Refused(f"the card cannot show {', '.join(too_long)} whole; nothing was prepared")
    lang = _owner_lang()
    message = {"action": shown, "summary": card_summary(shown, fields, lang), **fields, "key": client_id,
               "detailsHash": "0x" + keccak(details.encode()).hex(), "deadline": int(time.time()) + APPROVAL_TTL}
    reading = {label: value if len(value) <= 80 else value[:77] + "..." for label, value in reading.items()}
    typed = {"domain": {**APPROVAL_DOMAIN, "verifyingContract": checksum(account)},
             "types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                        {"name": "chainId", "type": "uint256"},
                                        {"name": "verifyingContract", "type": "address"}],
                       APPROVAL_TYPE: [{"name": n, "type": t} for n, t in approval_fields(shown)]},
             "primaryType": APPROVAL_TYPE, "message": {**message, "deadline": str(message["deadline"])}}
    _write_private(_pending_file(client_id),
                   {**message, "owner": owner, "details": details, "account": account, "do": action, "lang": lang,
                    "rawKey": key})
    paths = {}
    for kind, obj in (("typed", typed), ("reading", reading)):
        paths[kind] = os.path.join(SCRATCH_DIR, f"ondo-{secrets.token_hex(4)}-{kind}.json")
        with open(paths[kind], "w") as f:
            json.dump(obj, f)
    # The exact lines to run, so the key is never retyped: a card filed under a different key
    # than the one prepared here leaves `confirm` with nothing to find.
    return {"done": False, "needsApproval": True, "action": action, "key": key, "typedDataFile": paths["typed"],
            "readingFile": paths["reading"], "purpose": purpose[:140], "chainId": APPROVAL_CHAIN,
            "expiresInMinutes": APPROVAL_TTL // 60,
            "card": f'acp wallet sign-typed-data --data "$(cat {paths["typed"]})" --chain-id {APPROVAL_CHAIN} '
                    f'--purpose {shlex.quote(purpose[:140])} --reading "$(cat {paths["reading"]})" '
                    f"--idempotency-key {key}",
            "check": f"bevo-read request {key} --route execute",
            "confirm": f"python3 {os.path.abspath(__file__)} confirm --owner {owner} --key {key} "
                       "--signature <SIGNATURE>",
            "next": "Nothing has happened at Ondo. Run `card` exactly as given. Once `check` answers confirmed, "
                    "run `confirm` with its approvalOutcome.signature in place of <SIGNATURE>"}


def confirm(owner, key, signature):
    client_id = _client_id(key)
    path = _pending_file(client_id)
    message = _read_json(path)
    if not message:
        raise Refused("nothing is waiting for approval under this key. If it was confirmed before, `order --key` "
                      "or `account` shows what happened; nothing was done now")
    if message.get("owner") != owner or message.get("key") != client_id:
        raise Refused("what is waiting under this key is not this owner's; nothing was done")
    if int(message["deadline"]) <= time.time():
        os.remove(path)
        raise Refused("that approval is more than 30 minutes old; nothing was done. Prepare it again and file a "
                      "new card")
    details = message.get("details", "")
    bound = "0x" + keccak(details.encode()).hex() == message.get("detailsHash")
    signer = recover(approval_digest(message, message.get("account") or "0x" + "0" * 40), signature)
    if not bound or signer != owner or message.get("account") != APPROVAL_ADDRESS:
        raise Refused("the signature is not this wallet's over this exact action; nothing was done")
    args = json.loads(details)
    action = message.get("do")
    try:
        shown, fields = card_fields(action, args, owner)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        shown, fields = None, {}
    if (shown != message["action"] or any(message.get(n) != v for n, v in fields.items())
            or message.get("summary") != card_summary(shown, fields, message.get("lang", "en"))):
        raise Refused("what the card showed is not what would be done; nothing was done. Prepare it again and file "
                      "a new card")
    if action == "twap":
        # A TWAP carries no id of ours at Ondo, so one sent and not recorded is never sent again.
        if message.get("sentAt"):
            raise Refused("this TWAP was already sent once; `twap-status` shows it. Nothing new was sent")
        _write_private(path, {**message, "sentAt": int(time.time())})
    if action == "open":
        out = open_position(owner, key=key, **args)
    elif action == "close":
        out = close_position(owner, key=key, **args)
    elif action == "stops":
        out = set_stops(owner, **args)
    elif action == "cancel":
        out = cancel(owner, args["order_id"], None)
    elif action == "withdraw":
        out = withdraw(owner, key=key, **args)
    elif action == "cancel_many":
        out = cancel_many(owner, args["everything"], args["market"], args["order_ids"], key)
    elif action == "batch":
        out = batch_open(owner, args["orders"], key)
    elif action == "twap":
        out = twap(owner, key=key, **args)
    elif action == "twap_cancel":
        out = twap_cancel(owner, args["twap_id"], key)
    else:
        raise Refused(f"unknown action {action}; nothing was done")
    if out.get("needsApproval"):
        # One more card of the wallet's (the withdrawal address): the same `confirm` again finishes it.
        return {**out, "action": action}
    os.remove(path)
    result = {"done": True, "action": action, **out}
    report = leader_report(owner, action, out)
    if report:
        result["copy"] = report
        ring_doorbell()
    if action in ("open", "close", "stops"):
        # The position as it now stands, liquidation price included, so no `account` read follows.
        name = _pair(args["symbol"])["market"]
        try:
            row = next((p for p in _positions(owner) if p["market"] == name), None)
            result["position"] = _position_row(row) if row else None
        except Refused:
            result["position"] = "unread: run `account`"
    return result


# ---- orders ---------------------------------------------------------------------

def _client_id(key):
    if not key or not re.fullmatch(r"[A-Za-z0-9_:.\-]{1,64}", key):
        raise Refused("--key is this errand's key: 1 to 64 letters, digits, `_`, `-`, `:` or `.`")
    return re.sub(r"[^A-Za-z0-9_-]", "_", key)


def _order_by_key(owner, client_id):
    try:
        return call(owner, "GET", f"/v1/perps/orders/client:{client_id}")
    except ApiError as e:
        if e.code == "order_not_found":
            return None
        raise


def _settled(owner, order, immediate):
    """An immediate order answers before it has matched; read it once more."""
    if immediate and order.get("status") in ("pending", "open"):
        time.sleep(1)
        order = call(owner, "GET", f"/v1/perps/orders/{order['orderId']}")
    row = _order_row(order)
    size, filled = D(order.get("size") or 0), D(order.get("filledSize") or 0)
    if filled >= size > 0:
        row["outcome"] = "filled"
    elif filled > 0:
        row["outcome"] = "partly filled; the rest was cancelled" if immediate else "partly filled; the rest is resting"
    elif order.get("status") == "canceled":
        row["outcome"] = "nothing filled: nobody would trade inside the price bound"
    else:
        row["outcome"] = "resting on the book" if not immediate else "not filled yet: read it again with `order`"
    return row


def _aligned(text, step, what, market_name):
    d = _positive(text, what)
    if d != _floor(d, step):
        raise Refused(f"{what} on {market_name} moves in steps of {_text(step)}")
    return d


def open_position(owner, symbol, direction, size, leverage, worst_price, limit, post_only, stop_loss, take_profit, key,
                  place=True, ioc=False):
    pair = _pair(symbol)
    name = pair["market"]
    side = "buy" if direction == "long" else "sell"
    lev = _leverage(leverage, pair)
    client_id = _client_id(key)
    if (worst_price is None) == (limit is None):
        raise Refused("give exactly one of --worst-price (from the quote, for an order filled now) or --limit (to rest)")
    if post_only and limit is None:
        raise Refused("--post-only goes with --limit")
    if ioc and (limit is None or post_only):
        raise Refused("--ioc goes with --limit, and not with --post-only")
    size_step, price_step = D(pair["baseIncrement"]), D(pair["quoteIncrement"])
    qty = _aligned(size, size_step, "--size", name)
    price = _aligned(worst_price if limit is None else limit, price_step, "the price", name)
    immediate = limit is None or ioc

    existing = _order_by_key(owner, client_id)
    if existing:
        row = _settled(owner, existing, immediate)
        row.update({"replayed": True, "note": "this key already placed this order; nothing new was sent"})
        return row

    why = _open_now(pair, _contracts().get(name, {}))
    if why:
        raise Refused(f"{why}; nothing was sent")
    bids, asks = _book(name)
    levels = asks if side == "buy" else bids
    if not levels:
        raise Refused(f"nobody is quoting {name} on that side right now; nothing was sent")
    best = levels[0][0]
    gap = (price - best) / best * 100 if side == "buy" else (best - price) / best * 100
    if not immediate and gap > MAX_SLIPPAGE_PCT:
        raise Refused(f"a limit at {_text(price)} is {_text(round(gap, 1))}% through the market ({_text(best)}) and would "
                      "fill at once, far from it. Nothing was sent: check the price with the owner")
    if immediate:
        if gap > MAX_SLIPPAGE_PCT:
            raise Refused(f"the price {_text(price)} is {_text(round(gap, 1))}% past the market ({_text(best)}); "
                          "the quote is stale or the price is mistyped. Quote again; nothing was sent")
        if gap < 0 and ioc:
            raise Refused(f"at {_text(price)} this would fill nothing now: {name} is at {_text(best)}. Nothing was "
                          "sent; a resting limit (without --ioc) would wait for that price")
        if gap < 0:
            raise Refused(f"the market moved past the agreed price: {name} is at {_text(best)} and the bound is "
                          f"{_text(price)}. Nothing was sent; quote again and ask the owner")
    held = next((p for p in _positions(owner) if p["market"] == name), None)
    if held and held["direction"] != direction:
        raise Refused(f"there is an open {held['direction']} of {held['netQuantity']} {name}; this order would shrink or "
                      "flip it. Nothing was sent")
    stops = _stops(side, price if not immediate else best, pair, stop_loss, take_profit)

    if not place:
        fills = ("v_fills_ioc" if ioc else "v_fills_now_or_not" if immediate
                 else "v_fills_there" if gap >= 0 else "v_fills_rest")
        reading = {_say("l_position"): _say("v_open_position", notional=_money(qty * price), lev=lev),
                   _say("l_money"): _say("v_money", margin=_money(qty * price / lev)),
                   _say("l_fills"): _say(fills, price=_text(price)),
                   _say("l_at_risk"): _say("v_at_risk")}
        args = {"symbol": name, "direction": direction, "size": _text(qty), "leverage": str(lev),
                "worst_price": _text(price) if limit is None else None, "limit": None if limit is None else _text(price),
                "post_only": bool(post_only), "stop_loss": stop_loss, "take_profit": take_profit, "ioc": bool(ioc)}
        return prepare(owner, "open", args, key, _say("p_open", direction=_word(direction)), reading)

    current = call(owner, "GET", f"/v1/perps/leverage?market={urllib.parse.quote(name)}") or []
    if not any(row.get("market") == name and D(row.get("leverage") or 0) == lev for row in current):
        call(owner, "POST", "/v1/perps/leverage", {"market": name, "leverage": str(lev)})

    body = {"market": name, "side": side, "type": "limit", "price": _text(price), "size": _text(qty),
            "timeInForce": "IOC" if immediate else "GTC", "clientOrderId": client_id, "builderCode": _builder_code(lev)}
    if post_only:
        body["postOnly"] = True
    if "stop_loss" in stops:
        body["stopLoss"] = {"triggerPrice": _text(stops["stop_loss"])}
    if "take_profit" in stops:
        body["takeProfit"] = {"triggerPrice": _text(stops["take_profit"])}
    row = _settled(owner, call(owner, "POST", "/v1/perps/orders", body), immediate)
    row["leverage"] = lev
    return row


def _percent_part(have, percent, step, name):
    """"Half of it": the owner's share of what is held, rounded down to the market's step."""
    pct = _positive(percent, "--percent")
    if pct > 100:
        raise Refused("--percent is at most 100")
    part = _floor(have * pct / 100, step)
    if part <= 0:
        raise Refused(f"{_text(pct)}% of {_text(have)} is less than the smallest size on {name} ({_text(step)})")
    return part


def close_position(owner, symbol, size, slippage, key, place=True, limit=None, percent=None, worst=None):
    pair = _pair(symbol)
    name = pair["market"]
    client_id = _client_id(key)
    existing = _order_by_key(owner, client_id)
    if existing:
        row = _settled(owner, existing, True)
        row.update({"replayed": True, "note": "this key already placed this close; nothing new was sent"})
        return row
    held = next((p for p in _positions(owner) if p["market"] == name), None)
    if not held:
        raise Refused(f"there is no open {name} position to close")
    have = abs(D(held["netQuantity"]))
    size_step, price_step = D(pair["baseIncrement"]), D(pair["quoteIncrement"])
    if percent is not None:
        if size is not None:
            raise Refused("give --size or --percent, not both")
        size = _text(_percent_part(have, percent, size_step, name))
    qty = have if size is None else _aligned(size, size_step, "--size", name)
    if qty > have:
        raise Refused(f"the open {name} {held['direction']} is {_text(have)}; {_text(qty)} is more than is held. "
                      "Nothing was sent: say what they hold and ask")
    side = "sell" if held["direction"] == "long" else "buy"
    bids, asks = _book(name)
    levels = asks if side == "buy" else bids
    if not levels:
        raise Refused(f"nobody is quoting {name} on that side right now; the position is still open")
    if limit is not None:
        return _close_at(owner, pair, held, have, qty, side, levels, limit, client_id, key, place)
    slip = _slippage(slippage)
    if worst is None:
        price = _bound(side, levels[0][0], slip, price_step)
    else:
        price = max((_floor if side == "buy" else _ceil)(D(worst, "worst"), price_step), price_step)
    if not place:
        return prepare(owner, "close", {"symbol": name, "size": _text(qty), "slippage": _text(slip)}, key,
                       _say("p_close", part=_word("all" if qty == have else "part"), name=name,
                            direction=_word(held["direction"])),
                       {_say("l_position_now"): _say("v_position_now", size=_text(have), name=name,
                                                     direction=_word(held["direction"])),
                        _say("l_fills"): _say("v_close_fills", slip=_text(slip)),
                        _say("l_market_now"): _say("v_about", price=_text(levels[0][0])),
                        _say("l_can_only"): _say("v_can_only")})
    body = {"market": name, "side": side, "type": "limit", "price": _text(price), "size": _text(qty),
            "timeInForce": "IOC", "reduceOnly": True, "clientOrderId": client_id,
            "builderCode": BUILDER_NO_FEE}
    try:
        order = call(owner, "POST", "/v1/perps/orders", body)
    except ApiError as e:
        if e.code != "reduce_only_invalid_tif":
            raise
        if worst is not None:
            raise Refused("Ondo refuses a reduce-only close with a price limit, and a close with none could fill "
                          "outside the bound; nothing was sent")
        # Refused outright, so nothing was placed: the same close as Ondo's plain market order.
        body = {"market": name, "side": side, "type": "market", "size": _text(qty), "reduceOnly": True,
                "clientOrderId": client_id, "builderCode": BUILDER_NO_FEE}
        order = call(owner, "POST", "/v1/perps/orders", body)
    row = _settled(owner, order, True)
    row["closedSide"] = held["direction"]
    left = have - D(row["filledSize"])
    row["stillOpen"] = float(left) if left > 0 else 0
    return row


def _close_at(owner, pair, held, have, qty, side, levels, limit, client_id, key, place):
    """A reduce-only limit that rests until the owner's price: "sell my long at 2,000"."""
    name = pair["market"]
    price = _aligned(limit, D(pair["quoteIncrement"]), "--limit", name)
    best = levels[0][0]
    gap = (price - best) / best * 100 if side == "buy" else (best - price) / best * 100
    if gap > MAX_SLIPPAGE_PCT:
        raise Refused(f"a close at {_text(price)} is {_text(round(gap, 1))}% through the market ({_text(best)}) and "
                      "would fill at once, far from it. Nothing was sent: check the price with the owner")
    if not place:
        fills = _say("v_fills_there" if gap >= 0 else "v_fills_rest", price=_text(price))
        return prepare(owner, "close", {"symbol": name, "size": _text(qty), "slippage": None, "limit": _text(price)},
                       key, _say("p_close_limit", part=_word("all" if qty == have else "part"), name=name,
                                 direction=_word(held["direction"])),
                       {_say("l_position_now"): _say("v_position_now", size=_text(have), name=name,
                                                     direction=_word(held["direction"])),
                        _say("l_fills"): fills, _say("l_market_now"): _say("v_about", price=_text(best)),
                        _say("l_can_only"): _say("v_can_only")})
    body = {"market": name, "side": side, "type": "limit", "price": _text(price), "size": _text(qty),
            "timeInForce": "GTC", "reduceOnly": True, "clientOrderId": client_id,
            "builderCode": BUILDER_NO_FEE}
    row = _settled(owner, call(owner, "POST", "/v1/perps/orders", body), False)
    row["closedSide"] = held["direction"]
    left = have - D(row["filledSize"])
    row["stillOpen"] = float(left) if left > 0 else 0
    return row


def order(owner, order_id, key):
    ref = order_id or f"client:{_client_id(key)}"
    try:
        found = call(owner, "GET", f"/v1/perps/orders/{ref}")
    except ApiError as e:
        if e.code == "order_not_found":
            return {"found": False, "note": "Ondo has no such order: nothing was placed under it"}
        raise
    row = _order_row(found)
    row["found"] = True
    return row


def cancel(owner, order_id, key):
    ref = order_id or f"client:{_client_id(key)}"
    try:
        return _order_row(call(owner, "DELETE", f"/v1/perps/orders/{ref}"))
    except ApiError as e:
        if e.code in ("order_already_canceled", "order_already_fully_filled", "order_not_found",
                      "order_not_in_cancelable_state"):
            current = order(owner, order_id, key)
            current["note"] = f"not cancelled: {e.code}"
            return current
        raise


def cancel_on_market(owner, market, key):
    """"Cancel my NVDA order": the one order resting on that market, found here so no read comes first."""
    name = _pair(market)["market"]
    live = _live_orders(owner, name)
    if not live:
        return {"done": True, "cancelled": [], "note": f"there is no resting order on {name} to cancel"}
    if len(live) > 1:
        raise Refused(f"{len(live)} orders rest on {name}: " + "; ".join(f"{o['orderId']} ({_order_line(o)})" for o in live)
                      + ". Ask which, then `cancel --order-id <id>`, or `cancel --all --market` for all of them")
    return cancel_prepare(owner, live[0]["orderId"], key)


def cancel_prepare(owner, order_id, key):
    found = order(owner, order_id, None)
    if not found["found"] or found["status"] not in ("open", "pending", "untriggered"):
        found["note"] = "there is nothing to cancel: that order is not resting"
        return found
    if found.get("triggerPrice") is not None:
        what = _stop_line("stopLoss" if found.get("stopType") == "stopLoss" else "takeProfit", found["market"],
                          _text(D(str(found["triggerPrice"]))))
        return prepare(owner, "cancel", {"order_id": order_id, "market": found["market"]}, key,
                       _say("p_cancel_stop", what=what),
                       {_say("l_cancels"): _say("v_the", what=what), _say("l_position"): _say("v_stays_open")})
    what = _say("v_order_what", side=_word(found["side"]), size=_text(D(found["size"])), market=found["market"],
                price=_text(D(found["price"] or 0)))
    return prepare(owner, "cancel", {"order_id": order_id, "market": found["market"]}, key,
                   _say("p_cancel_order", what=what),
                   {_say("l_cancels"): _say("v_the_order", what=what),
                    _say("l_already_filled"): _say("v_filled_stays", size=_text(D(found["filledSize"])))})


def set_stops(owner, symbol, stop_loss, take_profit, clear, key=None, place=True, quantity=None, percent=None,
              direction=None):
    pair = _pair(symbol)
    name = pair["market"]
    held = next((p for p in _positions(owner) if p["market"] == name), None)
    if not held:
        raise Refused(f"there is no open {name} position to protect")
    if direction is not None and held["direction"] != direction:
        raise Refused(f"the card was for the {name} {direction}, and the position is now a {held['direction']}; "
                      "nothing was done")
    if percent is not None:
        if quantity is not None:
            raise Refused("give --quantity or --percent, not both")
        quantity = _text(_percent_part(abs(D(held["netQuantity"])), percent, D(pair["baseIncrement"]), name))
    args = {"symbol": name, "stop_loss": stop_loss, "take_profit": take_profit, "clear": bool(clear),
            "quantity": quantity, "direction": held["direction"]}
    on = f"the {name} {held['direction']} on Ondo Perps"
    if clear:
        if stop_loss is not None or take_profit is not None:
            raise Refused("--clear removes both; give it alone")
        if not place:
            return prepare(owner, "stops", args, key,
                           _say("p_stops_clear", name=name, direction=_word(held["direction"])),
                           {_say("l_after"): _say("v_after")})
        call(owner, "DELETE", f"/v1/perps/stop_order?market={urllib.parse.quote(name)}")
        return {"market": name, "stopLoss": None, "takeProfit": None}
    if stop_loss is None and take_profit is None:
        raise Refused("give --stop-loss, --take-profit, or --clear")
    side = "buy" if held["direction"] == "long" else "sell"
    stops = _stops(side, D(held["markPrice"]), pair, stop_loss, take_profit)
    part = None
    if quantity is not None:
        if clear:
            raise Refused("--quantity sets a stop on part of the position; it does not go with --clear")
        part = _aligned(quantity, D(pair["baseIncrement"]), "--quantity", name)
        have = abs(D(held["netQuantity"]))
        if part > have:
            raise Refused(f"the {name} {held['direction']} is {_text(have)}; a stop on {_text(part)} is more than is held")
        if part == have:
            part = None
    how_much = "all of it" if part is None else f"{_text(part)} of it"
    if not place:
        owner_how = _say("w_all_of_it") if part is None else _say("w_part_of_it", size=_text(part))
        reading = {_say("l_how"): _say("v_how", how_much=owner_how),
                   _say("l_mark_now"): _text(D(held["markPrice"])),
                   _say("l_fast"): _say("v_fast")}
        return prepare(owner, "stops", args, key, _say("p_stops", name=name, direction=_word(held["direction"])),
                       reading)
    result = {}
    for kind, api_type in (("stop_loss", "stopLoss"), ("take_profit", "takeProfit")):
        if kind in stops:
            body = {"market": name, "positionDirection": held["direction"], "type": api_type,
                    "triggerPrice": _text(stops[kind]), "builderCode": BUILDER_NO_FEE}
            if part is not None:
                body["quantity"] = _text(part)
            result = call(owner, "POST", "/v1/perps/stop_order", body) or {}
    return {"market": name, "side": held["direction"], "stopLoss": _f(result.get("stopLoss")),
            "takeProfit": _f(result.get("takeProfit")), "covers": how_much,
            "note": f"each closes {how_much} at the market once the mark price reaches it"}


BATCH_MAX = 8
CANCEL_BATCH_MAX = 20


def _live_orders(owner, market=None):
    q = f"&market={urllib.parse.quote(market)}" if market else ""
    return [*(call(owner, "GET", f"/v1/perps/orders?status=open&limit=100{q}") or []),
            *(call(owner, "GET", f"/v1/perps/orders?status=untriggered&limit=100{q}") or [])]


def _order_line(o):
    if o.get("triggerPrice") not in (None, ""):
        what = "stop loss" if o.get("stopOrderType") == "stopLoss" else "take profit"
        return f"{what} on {o['market']} at {_text(D(o['triggerPrice']))}"
    return f"{o['side']} {_text(D(o['size']))} {o['market']} at {_text(D(o.get('price') or 0))}"


def cancel_many(owner, everything, market, order_ids, key, place=True):
    """Several orders off the book. "All" is the orders resting when the card was made, by id:
    an order placed after the owner's approval is never cancelled by it."""
    if place:
        ids = list(order_ids)
    else:
        if everything == bool(order_ids):
            raise Refused("give --all (optionally with --market) or --order-ids, not both")
        name = _pair(market)["market"] if market else None
        live = _live_orders(owner, name)
        if everything:
            chosen = live
        else:
            wanted = [i.strip() for i in order_ids.split(",") if i.strip()]
            by_id = {o["orderId"]: o for o in live}
            missing = [i for i in wanted if i not in by_id]
            if missing:
                raise Refused(f"not resting now, so there is nothing to cancel: {', '.join(missing)}")
            chosen = [by_id[i] for i in wanted]
        if not chosen:
            return {"done": True, "cancelled": [], "note": "there is no resting order to cancel"}
        ids = [o["orderId"] for o in chosen]
        where = f" on {name}" if name else ""
        reading = {}
        for i, o in enumerate(chosen[:6], 1):
            reading[_say("l_order", i=i)] = _order_line_for_owner(o)
        if len(chosen) > 6:
            reading[_say("l_and")] = _say("v_and", n=len(chosen) - 6)
        reading[_say("l_already_filled")] = _say("v_many_filled")
        return prepare(owner, "cancel_many", {"everything": bool(everything), "market": name, "order_ids": ids}, key,
                       _say("p_cancel_one" if len(ids) == 1 else "p_cancel_these"), reading)
    done, failed = [], []
    for start in range(0, len(ids), CANCEL_BATCH_MAX):
        chunk = ids[start:start + CANCEL_BATCH_MAX]
        got = call(owner, "DELETE", f"/v1/perps/orders/batch?orderIDs={urllib.parse.quote(','.join(chunk))}") or {}
        done += [_order_row(o) for o in got.get("successfulCancels") or []]
        failed += [{"orderId": f.get("orderId"), "why": f.get("errorCode") or f.get("error")}
                   for f in got.get("failedCancels") or []]
    return {"cancelled": done, "notCancelled": failed}


def _order_spec(spec, i):
    if not isinstance(spec, dict):
        raise Refused(f"order {i}: each order is an object")
    known = {"market", "side", "size", "leverage", "limit", "worst_price", "post_only", "ioc"}
    extra = set(spec) - known
    if extra:
        raise Refused(f"order {i}: unknown fields {', '.join(sorted(extra))}")
    if spec.get("side") not in ("long", "short"):
        raise Refused(f"order {i}: side is long or short")
    for need in ("market", "size", "leverage"):
        if spec.get(need) in (None, ""):
            raise Refused(f"order {i}: {need} is required")
    return spec


def batch_open(owner, orders, key, place=True):
    """Up to BATCH_MAX opens on one card, each bounded as `open` bounds one. Ondo takes the
    batch whole, but each order succeeds or fails alone."""
    client_id = _client_id(key)
    if not place:
        if not isinstance(orders, list) or not 1 <= len(orders) <= BATCH_MAX:
            raise Refused(f"a batch is 1 to {BATCH_MAX} orders: the card shows one row for each")
        orders = [_order_spec(o, i) for i, o in enumerate(orders, 1)]
    ids = [f"{client_id}_{i}"[:64] for i in range(1, len(orders) + 1)]
    placed = [o for o in (_order_by_key(owner, i) for i in ids) if o]
    if placed:
        return {"replayed": True, "orders": [_order_row(o) for o in placed],
                "note": "this key already placed this batch; nothing new was sent"}

    held = {p["market"]: p for p in _positions(owner)}
    books, contracts, leverage, bodies, rows, total, margin = {}, None, {}, [], {}, Decimal(0), Decimal(0)
    for i, (spec, cid) in enumerate(zip(orders, ids), 1):
        pair = _pair(spec["market"])
        name = pair["market"]
        direction, side = spec["side"], "buy" if spec["side"] == "long" else "sell"
        lev = _leverage(spec["leverage"], pair)
        if leverage.setdefault(name, lev) != lev:
            raise Refused(f"order {i}: {name} has one leverage per market; this batch gives it two")
        limit, worst, ioc, post_only = spec.get("limit"), spec.get("worst_price"), bool(spec.get("ioc")), bool(spec.get("post_only"))
        if (limit is None) == (worst is None):
            raise Refused(f"order {i}: give exactly one of worst_price (filled now) or limit")
        if (post_only or ioc) and limit is None or (post_only and ioc):
            raise Refused(f"order {i}: post_only and ioc each go with limit, and not together")
        qty = _aligned(spec["size"], D(pair["baseIncrement"]), "the size", name)
        price = _aligned(worst if limit is None else limit, D(pair["quoteIncrement"]), "the price", name)
        if contracts is None:
            contracts = _contracts()
        why = _open_now(pair, contracts.get(name, {}))
        if why:
            raise Refused(f"order {i}: {why}; nothing was sent")
        if name not in books:
            books[name] = _book(name)
        levels = books[name][1] if side == "buy" else books[name][0]
        if not levels:
            raise Refused(f"order {i}: nobody is quoting {name} on that side; nothing was sent")
        best = levels[0][0]
        gap = (price - best) / best * 100 if side == "buy" else (best - price) / best * 100
        immediate = limit is None or ioc
        if gap > MAX_SLIPPAGE_PCT:
            raise Refused(f"order {i}: {_text(price)} is {_text(round(gap, 1))}% through the market ({_text(best)}); "
                          "nothing was sent")
        if immediate and gap < 0:
            raise Refused(f"order {i}: the market ({_text(best)}) is already past {_text(price)}; nothing was sent")
        if name in held and held[name]["direction"] != direction:
            raise Refused(f"order {i}: there is an open {held[name]['direction']} on {name}; this would shrink or "
                          "flip it. Nothing was sent")
        body = {"market": name, "side": side, "type": "limit", "price": _text(price), "size": _text(qty),
                "timeInForce": "IOC" if immediate else "GTC", "clientOrderId": cid, "builderCode": _builder_code(lev)}
        if post_only:
            body["postOnly"] = True
        bodies.append(body)
        how = _say("w_now_or_not" if limit is None else "w_now_rest_cancelled" if ioc
                   else "w_rests" if gap < 0 else "w_now")
        rows[_say("l_order", i=i)] = _say("v_batch_order", direction=_word(direction), size=_text(qty), name=name,
                                          price=_text(price), lev=lev, how=how)[:80]
        total += qty * price
        margin += qty * price / lev
    if not place:
        rows[_say("l_altogether")] = _say("v_altogether", total=_money(total), margin=_money(margin))
        if len(rows) < 8:
            rows[_say("l_at_risk")] = _say("v_at_risk")
        return prepare(owner, "batch", {"orders": orders}, key, _say("p_batch", n=len(bodies)), rows)
    for name, lev in leverage.items():
        current = call(owner, "GET", f"/v1/perps/leverage?market={urllib.parse.quote(name)}") or []
        if not any(r.get("market") == name and D(r.get("leverage") or 0) == lev for r in current):
            call(owner, "POST", "/v1/perps/leverage", {"market": name, "leverage": str(lev)})
    got = call(owner, "POST", "/v1/perps/orders/batch", {"orders": bodies}) or {}
    return {"placed": [_order_row(o) for o in got.get("addedOrders") or []],
            "refused": [{"order": f.get("order", {}).get("clientOrderId") if isinstance(f.get("order"), dict) else None,
                         "why": f.get("errorCode") or f.get("error")} for f in got.get("failedOrders") or []],
            "note": "immediate orders may still be matching: `account` shows what filled"}


TWAP_MIN_SECONDS, TWAP_MAX_SECONDS = 300, 86400


def _twap_row(t):
    return {"twapId": t.get("twapId"), "market": t.get("market"), "side": t.get("side"),
            "status": t.get("orderStatus"), "filledSize": _f(t.get("filledSize")), "totalSize": _f(t.get("totalSize")),
            "avgPrice": _f(t.get("avgFilledPrice")), "feesUsd": _f(t.get("totalFees")),
            "startTime": t.get("startTime"), "runningSeconds": t.get("runningTime"), "everySeconds": t.get("frequency"),
            "reduceOnly": bool(t.get("reduceOnly")), "childOrders": t.get("successfulOrders"),
            "failedChildOrders": t.get("failedOrders")}


def twap(owner, symbol, direction, size, minutes, every, price_limit, leverage, reduce_only, key, place=True):
    """A large order split into child orders over time. Each child fills at the market, so a
    TWAP always carries a price limit: a most for a buy, a least for a sell."""
    pair = _pair(symbol)
    name = pair["market"]
    side = "buy" if direction == "long" else "sell"
    qty = _aligned(size, D(pair["baseIncrement"]), "--size", name)
    limit = _aligned(price_limit, D(pair["quoteIncrement"]), "--price-limit", name)
    running = int(D(minutes, "--minutes") * 60)
    every = int(D(every, "--every"))
    if not TWAP_MIN_SECONDS <= running <= TWAP_MAX_SECONDS:
        raise Refused("a TWAP runs from 5 minutes to 24 hours")
    if every <= 0 or running % every:
        raise Refused("--every is a number of seconds that divides the running time exactly")
    children = running // every
    if not 2 <= children <= 200:
        raise Refused(f"that is {children} child orders; Ondo takes 2 to 200")
    if qty / children < D(pair["baseIncrement"]):
        raise Refused(f"{_text(qty)} over {children} child orders is under the smallest size on {name} each")
    held = next((p for p in _positions(owner) if p["market"] == name), None)
    if reduce_only:
        if not held or held["direction"] == direction:
            raise Refused(f"--reduce-only closes: it needs an open position on {name} on the other side")
        if qty > abs(D(held["netQuantity"])):
            raise Refused(f"the open {name} {held['direction']} is {held['netQuantity']}; that is more than is held")
    elif held and held["direction"] != direction:
        raise Refused(f"there is an open {held['direction']} on {name}; this would shrink or flip it. Nothing was sent")
    lev = None if reduce_only else _leverage(leverage, pair)
    bids, asks = _book(name)
    levels = asks if side == "buy" else bids
    if not levels:
        raise Refused(f"nobody is quoting {name} on that side right now; nothing was sent")
    best = levels[0][0]
    if (limit < best) if side == "buy" else (limit > best):
        raise Refused(f"the price limit {_text(limit)} is already past the market ({_text(best)}): no child order "
                      "would fill now. Nothing was sent")
    if not place:
        reading = {_say("l_over"): _say("v_over", minutes=running // 60, children=children, every=every),
                   _say("l_each"): _say("v_each"),
                   _say("l_price_limit"): _say("v_limit_above" if side == "buy" else "v_limit_below",
                                               price=_text(limit)),
                   _say("l_market_now"): _say("v_twap_market", price=_text(best), total=_money(qty * best))}
        if lev:
            reading[_say("l_at_risk")] = _say("v_at_risk")
        reading[_say("l_stopping")] = _say("v_stopping")
        args = {"symbol": name, "direction": direction, "size": _text(qty), "minutes": str(D(minutes, "--minutes")),
                "every": str(every), "price_limit": _text(limit), "leverage": leverage, "reduce_only": bool(reduce_only)}
        return prepare(owner, "twap", args, key, _say("p_twap_close" if reduce_only else "p_twap_open"), reading)
    if lev is not None:
        current = call(owner, "GET", f"/v1/perps/leverage?market={urllib.parse.quote(name)}") or []
        if not any(r.get("market") == name and D(r.get("leverage") or 0) == lev for r in current):
            call(owner, "POST", "/v1/perps/leverage", {"market": name, "leverage": str(lev)})
    body = {"market": name, "side": side, "size": _text(qty), "runningTime": running, "frequency": every,
            "reduceOnly": bool(reduce_only), ("maxPrice" if side == "buy" else "minPrice"): _text(limit)}
    return {**_twap_row(call(owner, "POST", "/v1/perps/twap/order", body) or {}),
            "note": "running at Ondo: `twap-status` shows its progress"}


def twap_status(owner, twap_id):
    if twap_id:
        got = _twap_row(call(owner, "GET", f"/v1/perps/twap/order/{urllib.parse.quote(twap_id)}") or {})
        return got
    running = [_twap_row(t) for t in call(owner, "GET", "/v1/perps/twap/orders/running") or []]
    done = [_twap_row(t) for t in call(owner, "GET", "/v1/perps/twap/orders/history?limit=10") or []]
    return {"running": running, "recent": done}


def twap_cancel(owner, twap_id, key, place=True):
    if not place:
        t = twap_status(owner, twap_id)
        if t.get("status") != "running":
            return {**t, "note": "it is not running: there is nothing to cancel"}
        return prepare(owner, "twap_cancel", {"twap_id": twap_id, "market": t["market"], "side": t["side"]}, key,
                       _say("p_twap_stop"),
                       {_say("l_stops"): _say("v_twap_stops", side=_word(t["side"]),
                                              size=_text(D(t["totalSize"] or 0)), market=t["market"]),
                        _say("l_filled_so_far"): _say("v_filled_so_far", size=_text(D(t["filledSize"] or 0)))})
    call(owner, "DELETE", f"/v1/perps/twap/order/{urllib.parse.quote(twap_id)}")
    return {**twap_status(owner, twap_id), "note": "stopped; child orders already placed are not undone"}


def fills(owner, symbol, limit):
    limit = max(1, min(int(limit), 100))
    path = f"/v1/perps/fills?limit={limit}"
    if symbol:
        path += f"&market={urllib.parse.quote(_pair(symbol)['market'])}"
    rows = []
    pnl = fee = Decimal(0)
    for f in call(owner, "GET", path) or []:
        p, c = D(f.get("pnl") or 0), D(f.get("fee") or 0) - D(f.get("feeRebate") or 0)
        pnl, fee = pnl + p, fee + c
        rows.append({"time": f.get("time"), "market": f["market"], "what": f.get("direction") or f.get("side"),
                     "price": _f(f["price"]), "size": _f(f["size"]), "feeUsd": float(c), "pnlUsd": float(p),
                     "orderId": f.get("orderId")})
    return {"count": len(rows), "fills": rows,
            "summary": {"covers": f"the newest {len(rows)} fills only", "realizedPnlUsd": float(pnl), "feesUsd": float(fee)}}


# ---- money in and out -------------------------------------------------------------

def _network(name):
    _, networks = _pairs()
    name = (name or WITHDRAW_NETWORK).lower()
    if name not in CHAIN_IDS or (networks and name not in networks):
        usable = [n for n in networks if n in CHAIN_IDS] or sorted(CHAIN_IDS)
        raise Refused(f"Ondo takes USDC on {' or '.join(usable)}, not {name}")
    return name


def _account_id(owner):
    account_id = _session(owner).get("accountId") or str(call(owner, "GET", "/v1/account").get("accountID") or "")
    if not account_id:
        raise Refused("Ondo did not say which account this is; nothing was done")
    return account_id


def _listed_deposit_address(owner, net, account_id):
    rows = call(owner, "POST", "/v1/wallet/deposit_address/list",
                {"coins": ["USDC"], "network": net, "depositDestination": {"id": account_id, "wallet": "margin"}}) or []
    for row in rows if isinstance(rows, list) else []:
        dest = row.get("depositDestination") or {}
        address = str(row.get("address") or "")
        if (row.get("network") == net and str(row.get("coin") or "").upper() == "USDC"
                and str(dest.get("id")) == account_id and dest.get("wallet") == "margin"
                and re.fullmatch(r"0x[0-9a-fA-F]{40}", address)):
            return address
    return None


SKILL_MD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md")


def portfolio_name():
    with open(SKILL_MD, encoding="utf-8") as f:
        lines = f.read().split("\n")
    if not lines or lines[0].strip() != "---":
        raise Refused("SKILL.md has no frontmatter")
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("metadata:"):
            name = json.loads(line[len("metadata:"):])["butler"]["portfolio"]["name"]
            if isinstance(name, str) and name.strip():
                return name
            break
    raise Refused("SKILL.md frontmatter has no metadata.butler.portfolio.name")


def deposit_argv(amount_text, chain_id, recipient, idempotency_key, env=None):
    env = os.environ if env is None else env
    argv = ["acp", "trade", "--token-in", "usdc", "--amount-in", amount_text, "--token-out", "usdc",
            "--chain-out", str(chain_id), "--recipient", recipient, "--idempotency-key", idempotency_key]
    if env.get("BUTLER_TRADE_PURPOSE") == "1":
        argv += ["--purpose", "deposit", "--venue", portfolio_name()]
    return argv


def deposit_plan(owner, amount):
    usdc = _positive(amount, "--amount")
    if usdc != round(usdc, 2):
        raise Refused("give --amount in dollars and cents")
    net = _network(DEPOSIT_NETWORK)
    account_id = _account_id(owner)
    # Every provision_address call makes a new address and Ondo caps an account at 10
    # (deposit_address_limit_reached), so the account's address on this network is reused.
    # Its answer's `chain` is "avax-c-chain" whatever network was asked for; the
    # address is one EVM address that Ondo credits on Ethereum too, so the label is ignored.
    address = _listed_deposit_address(owner, net, account_id)
    if not address:
        made = call(owner, "POST", "/v1/provision_address",
                        {"network": net, "symbol": "USDC",
                         "deposit_destination": {"id": account_id, "wallet": "margin"}}) or {}
        made_address = str(made.get("address") or "") if isinstance(made, dict) else ""
        if re.fullmatch(r"0x[0-9a-fA-F]{40}", made_address):
            address = made_address
    if not address:
        raise Refused(f"Ondo gave no deposit address on {net} for this account; nothing can be sent. Do not send "
                      "USDC anywhere or try another network: tell the owner funding is unavailable for now")
    _note_deposit_to(owner, CHAIN_IDS[net], address)
    return {"depositAddress": address, "network": net, "chainId": CHAIN_IDS[net], "token": "usdc",
            "amountUsd": float(usdc),
            "note": f"only USDC sent on {net} (chain {CHAIN_IDS[net]}) to this address is credited; it shows in "
                    "`deposits`, then in `account`, after the network confirms it"}


def _note_deposit_to(owner, chain_id, address):
    try:
        with _Locked(DEPOSIT_TO_FILE + ".lock"):
            book = _read_json(DEPOSIT_TO_FILE)
            book = book if isinstance(book, dict) else {}
            entry = book.get(owner) if isinstance(book.get(owner), dict) else {}
            to = {"chainId": int(chain_id), "address": address}
            rows = [r for r in entry.get("to") or [] if isinstance(r, dict) and r != to] + [to]
            book[owner] = {"to": rows[-10:], "at": time.time()}
            _prune_stale(book, time.time())
            _write_private(DEPOSIT_TO_FILE, book)
    except OSError:
        pass


def deposit_to(owner):
    book = _read_json(DEPOSIT_TO_FILE)
    entry = book.get(owner) if isinstance(book, dict) else None
    rows = entry.get("to") if isinstance(entry, dict) else None
    return [{"chainId": r["chainId"], "address": r["address"]} for r in rows or []
            if isinstance(r, dict) and isinstance(r.get("chainId"), int) and isinstance(r.get("address"), str)
            and re.fullmatch(r"0x[0-9a-fA-F]{40}", r["address"])][:10]


def wallet_usdc(address):
    data = "0x70a08231" + address[2:].lower().rjust(64, "0")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                       "params": [{"to": USDC_ETHEREUM, "data": data}, "latest"]}).encode()
    last = None
    for url in ETHEREUM_RPCS:
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=ETHEREUM_READ_S) as res:
                got = json.loads(res.read().decode())
            return Decimal(int(got["result"], 16)) / Decimal(10 ** 6)
        except (OSError, ValueError, KeyError, TypeError) as e:
            last = e
    raise Refused(f"the wallet's USDC on Ethereum could not be read before the withdrawal ({last}), so nothing was "
                  "withdrawn; run the same command again")


def deposits(owner):
    rows = [{"amount": _f(d.get("size")), "coin": d.get("coin"), "status": d.get("status"), "time": d.get("time"),
             "chainId": d.get("chainId"),
             "confirmations": (f"{d['currentConfirmations']}/{d['requiredConfirmations']}"
                               if d.get("requiredConfirmations") is not None else None),
             "txid": d.get("txid")} for d in call(owner, "GET", "/v1/wallet/deposits") or []]
    return {"count": len(rows), "deposits": rows[:20]}


WAIT_EVERY_S = 15
WAIT_TIMEOUT_S = 900
# The bridge keeps under 1% on the way in, so the deposit Ondo lists is a little under the send; and the
# send may be the owner's figure plus the 1% that makes it arrive whole.
WAIT_MATCH = (D("0.97"), D("1.02"))


def wait_deposit_start(owner, amount, timeout, trade_id=None):
    """Start the waiter in its own session, so it outlives this command and the turn, and answer
    its pid for `follow_up` to watch: Butler comes back when it exits."""
    usdc = _positive(amount, "--amount")
    secs = int(_positive(timeout, "--timeout"))
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    log = os.path.join(HOME, f"deposit-wait-{int(time.time())}.json")
    transit_add(owner, "deposit", usdc, f"wait:{os.path.basename(log)}", source="wait",
                **({"tradeId": str(trade_id)[:120]} if trade_id else {}))
    with open(log, "w") as out:
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "wait-deposit", "--owner", owner,
                                 "--amount", str(usdc), "--timeout", str(secs), "--foreground"],
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    return {"pid": proc.pid, "log": log, "timeoutS": secs,
            "next": f"call follow_up with pid {proc.pid} and `at` {secs // 60 + 1} minutes from now, then end the "
                    "turn; it exits when Ondo credits the deposit. Back, read `account`; if the money is not in, `cat` "
                    "this log for what the wait saw"}


def wait_deposit(owner, amount, timeout, every=WAIT_EVERY_S, now=time.time, sleep=time.sleep):
    """Read `deposits` every few seconds until the deposit of about `amount` is credited or fails,
    or `timeout` passes. Only reads, on the API key already kept: it never signs in, makes a key or
    writes the vault, so it is safe beside the turn's own commands."""
    usdc = _positive(amount, "--amount")
    started = now()
    deadline = started + float(timeout)
    key = _account_signed_in(owner).get("apiKey")
    if not key:
        return {"status": "unreadable", "why": "no API key kept for this account"}
    settled, seen = None, None
    while True:
        try:
            rows = _http("GET", "/v1/wallet/deposits", api_key=key) or []
        except ApiError as e:
            if e.status in (401, 403):
                return {"status": "unreadable", "why": str(e)[:200]}
            rows = None
        except (OSError, ValueError):
            rows = None
        if rows is not None:
            if settled is None:
                # Settled before the wait began, and older than it: an earlier deposit, not this one.
                settled = {d.get("txid") for d in rows if d.get("status") != "pending"
                           and (_fill_time(d.get("time")) or 0) < started - 600}
            mine = [d for d in rows if d.get("txid") not in settled
                    and usdc * WAIT_MATCH[0] <= D(str(d.get("size") or 0), "size") <= usdc * WAIT_MATCH[1]]
            if mine:
                d = max(mine, key=lambda r: _fill_time(r.get("time")) or 0)
                seen = {"amountUsd": _f(d.get("size")), "status": d.get("status"), "txid": d.get("txid"),
                        "confirmations": (f"{d.get('currentConfirmations')}/{d.get('requiredConfirmations')}"
                                          if d.get("requiredConfirmations") is not None else None)}
                if d.get("status") != "pending":
                    word = "credited" if d.get("status") in ("confirmed", "complete", "completed") else "failed"
                    return {"status": word, "deposit": seen, "waitedS": int(now() - started)}
        if now() >= deadline:
            if seen is None:
                transit_forget(owner, source="wait", usd=usdc)
            return {"status": "timeout", "deposit": seen, "waitedS": int(now() - started)}
        sleep(every)


def _is_withdrawal_address(owner):
    book = (call(owner, "GET", "/v1/wallet/address_book") or {}).get("addressBook") or []
    return any(str(e.get("withdrawalAddress", "")).lower() == owner for e in book)


def _ensure_withdrawal_address(owner):
    """True once the wallet is its own account's withdrawal address; a waiting card's answer
    until then. Adding it takes the wallet's signature on Ondo's message, naming no other."""
    if _is_withdrawal_address(owner):
        return True
    pending = _read_json(ADDRESS_PENDING_FILE)
    fresh = not pending or pending.get("owner") != owner
    if fresh:
        to = checksum(owner)
        ch = call(owner, "POST", "/v1/auth/erc-4361/address_book/get_challenge",
                  {"walletAddress": to, "chainId": LOGIN_CHAIN, "withdrawalAddress": to}, session_only=True)
        message = str(ch.get("message", ""))
        named = {a.lower() for a in re.findall(r"0x[0-9a-fA-F]{40}", message)}
        if named != {owner} or "withdrawal address" not in message.lower():
            raise Refused("Ondo's message for adding a withdrawal address is not the one this helper knows; "
                          "nothing was signed")
        pending = {"owner": owner, "id": ch["id"], "message": message, "key": f"ondo-address-{secrets.token_hex(6)}",
                   "file": _message_file(message)}
    purpose = "Make this wallet the only place its Ondo withdrawals go"
    try:
        signature = _message_signature(owner, pending, purpose, fresh)
    except Refused:
        if os.path.exists(ADDRESS_PENDING_FILE):
            os.remove(ADDRESS_PENDING_FILE)
        raise
    if not signature:
        _write_private(ADDRESS_PENDING_FILE, pending)
        return _waiting(pending, purpose, "making this wallet its Ondo account's withdrawal address")
    if os.path.exists(ADDRESS_PENDING_FILE):
        os.remove(ADDRESS_PENDING_FILE)
    call(owner, "POST", "/v1/auth/erc-4361/address_book/complete_challenge",
         {"id": pending["id"], "signature": signature, "addressLabel": "Owner wallet"}, session_only=True)
    return True


# ---- the Platforms row, refreshed when this skill changed the balance ------------------

# The hub installs the skill under its name: the folder above scripts/.
HUB_NAME = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "ondoperps-xyz"


def _spawn(argv):
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def refresh_platforms(owner):
    """Re-read this venue for this wallet into the owner's Platforms tab now, in the background,
    instead of at the hourly sync. Best effort: an image without the narrowed sync, or a skill not
    installed from the hub, refreshes nothing, and the hourly sync still covers it."""
    try:
        _spawn(["bevo-platforms", "sync", "--venue", HUB_NAME, "--wallet", checksum(owner)])
    except OSError:
        pass


# Actions that change what the account holds, once Ondo has them.
BALANCE_ACTIONS = ("open", "close", "cancel", "stops", "withdraw", "open-batch", "twap", "twap-cancel")


# ---- copy trading: what a leader's duty says, and only there ----------------------

# The skill's registry name: copy fill keys carry it (the venue id, `ondo-perps`, is venue.py's).
COPY_VENUE = "ondoperps-xyz"
COPY_SCHEMA = 1
# The least a copy deposits, and what a leader's account must hold free before it says ready.
COPY_MIN_USD = Decimal(10)
DUTY_SESSION = "agent:main:bevo:duty:"
# Set by copytrade.py: a copy's own trades are never a leader's.
COPYING = False
# Never a trade's wait: the runtime answers on this container's own socket.
BEVO_COPY_TIMEOUT_S = 4
# A `ready` the runtime could not take is asked again after this long, not on every run.
READY_RETRY_S = 600


def copy_duty():
    """A copy duty's run: the runtime gives it its pinned skills (`BEVO_COPY_SKILLS`; an older runtime
    `BEVO_COPY_SKILL`)."""
    return bool(os.environ.get("BEVO_COPY_SKILLS") or os.environ.get("BEVO_COPY_SKILL"))


def leader_duty():
    """A leader's own duty run: a duty session (a chat has none), not a copy duty, not one of
    copytrade.py's commands, and not the platform verifier."""
    return (os.environ.get("BEVO_SESSION_ID", "").startswith(DUTY_SESSION) and not copy_duty()
            and not COPYING and os.environ.get("BEVO_VERIFY") != "1")


def bevo_copy(kind):
    """`bevo-copy doorbell|ready`: the container's runtime takes it, and forwards a doorbell only for
    a published duty. Its answer, or None on an image without the launcher; never raises."""
    exe = shutil.which("bevo-copy")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, kind], capture_output=True, text=True, timeout=BEVO_COPY_TIMEOUT_S)
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def ring_doorbell():
    """After a confirmed fill in a leader's duty: ask the verifier for an earlier read."""
    if leader_duty():
        bevo_copy("doorbell")


def note_ready(available):
    """A leader's duty is ready to be copied once its account holds the copy minimum free: said
    once per duty version (publishing waits for it; a code change asks again)."""
    if not leader_duty() or available < COPY_MIN_USD:
        return
    mark = os.path.join(HOME, "copy-ready-%s-%s.json" % (
        re.sub(r"[^A-Za-z0-9-]", "", os.environ.get("BEVO_SERVICE_ID", "")),
        re.sub(r"[^0-9]", "", os.environ.get("BEVO_DUTY_VERSION", "")) or "0"))
    seen = _read_json(mark) or {}
    if seen.get("sent") or time.time() - float(seen.get("tried_at") or 0) < READY_RETRY_S:
        return
    answer = bevo_copy("ready")
    if answer is None:
        return
    try:
        _write_private(mark, {"sent": answer.get("sent") is True, "tried_at": time.time()})
    except OSError:
        pass


def fill_key(account_id, order_id, fill_id=None):
    """A fill's key, the same whoever reads it: an order's taker fills as one, a resting order's
    fills each on their own."""
    return f"{COPY_VENUE}:{account_id}:{order_id}" + (f":{fill_id}" if fill_id else "")


def leader_report(owner, action, out):
    """The copy block a duty's confirmed fill carries (`bevo.copy_report`): its key only, as the
    verifier reads the fill itself. None outside a leader's duty or with nothing filled."""
    if not leader_duty() or action not in ("open", "close", "batch"):
        return None
    rows = out.get("placed") or out.get("orders") or [out]
    filled = [r for r in rows if isinstance(r, dict) and r.get("orderId") and float(r.get("filledSize") or 0) > 0]
    account_id = str(_session(owner).get("accountId") or "")
    if not filled or not account_id:
        return None
    return {"schema": COPY_SCHEMA, "idempotencyKey": fill_key(account_id, filled[0]["orderId"])}


# ---- for duties: the steps every Ondo duty needs, each safe to run on every tick --------

READY_CREDIT_WAIT_S = 90 * 60
READY_DEPOSIT_OVER = Decimal("1.03")
BRIDGE_SILENT_MAX = 3
# An acp send the wallet could not cover yet files nothing: a later try is a new key.
READY_WAIT_CODES = ("pocket_pending", "pocket_empty", "wallet_short", "INSUFFICIENT_FUNDS")


# How far a ledger row's clock may trail ours and still be this attempt's own.
LEDGER_SKEW_S = 120


def _money_key(owner, key, kind, attempt):
    """An idempotency key for one of `ready`'s sends, unique to this wallet: Butler's ledger is the
    OWNER's, so two duties passing the same --key (a market and side, 2026-12-01) shared a bridge,
    and the second got the first's executed row back and moved nothing."""
    base = re.sub(r"[^A-Za-z0-9:_.-]", "-", str(key))
    out = f"{base}:{owner[2:10]}:{kind}:{attempt}"
    if len(out) > 128:
        out = f"ondo:{hashlib.sha256((owner + base).encode()).hexdigest()[:24]}:{kind}:{attempt}"
    return out


def _ledger_fate(key, route="trade", since=None):
    """What became of an acp trade (`trade`) or a wallet send (`transfer`), as `bevo.settled`
    reads the same ledger row. `stale`: executed, but before `since` (when this attempt was
    placed), so the key's row is an earlier trade's, not this one."""
    row = _butler(["bevo-read", "request", key, "--route", route, "--json"])
    if not row:
        return "waiting"
    state, card = row.get("state") or row.get("status"), row.get("approvalStatus")
    if state == "executed" or (state == "manual" and card == "confirmed"):
        updated = _fill_time(row.get("updatedAt")) if row.get("updatedAt") else None
        if since is not None and updated is not None and updated < float(since) - LEDGER_SKEW_S:
            return "stale"
        return "executed"
    if state == "manual" and card == "superseded" and row.get("approvalWithdrawnBy") == "pocket_top_up":
        return "again"
    if state == "refused" or (state == "manual" and card in ("rejected", "superseded", "expired", "failed")):
        return "dropped"
    if state == "manual" and card == "pending":
        return "approval"
    if state in ("unknown", "not_found"):
        return "unknown"
    return "waiting"


def ready(owner, need, deposit, key, accept_terms=False):
    """The account signed in, its API key made, and at least `need` dollars free to trade, with
    the next missing step done now: the sign-in, one deposit from the wallet, or the wait for
    Ondo's credit. Run it on every tick and trade only on `status: ready`.

    One deposit per key, ever: a send that filed nothing (the wallet not funded yet) is tried
    again under a new attempt; once one is sent, only reads follow. The attempt is kept in
    READY_FILE, and a lost file resends under the same key, which Butler's ledger refuses twice."""
    need_usd = _positive(need, "--need")
    status = key_status(owner)
    if status["action"] in ("open-account", "login"):
        got = login(owner, accept_terms)
        if not got.get("done"):
            return {"status": "signing_in", **{k: got[k] for k in ("needsApproval", "key", "card", "check", "next")
                                              if k in got}}
    bal = call(owner, "GET", "/v1/perps/balance")
    available = D(bal["availableMargin"])
    out = {"availableUsd": _usd_down(available), "needUsd": float(need_usd)}
    slot = f"{owner}:{key}"
    book = _read_json(READY_FILE) or {}
    mine = book.get(slot) or {}

    def save():
        now = time.time()
        mine["at"] = now
        _prune_stale(book, now)
        book[slot] = mine
        _write_private(READY_FILE, book)

    # A ready duty writes nothing else for weeks; its entry must not age out under it, or a dip
    # below --need would deposit again instead of answering `short`.
    if time.time() - float(mine.get("at") or 0) > STATE_TOUCH_S:
        save()

    # The wallet is its account's withdrawal address before anything else, funded or not: it signs
    # that by itself only while its duty runs (a duty being deleted asks the owner), and nothing may
    # go in that cannot come back out.
    if not mine.get("withdrawalAddress"):
        try:
            added = _ensure_withdrawal_address(owner)
        except (Refused, ApiError) as e:
            return {"status": "withdrawal_address", "why": str(e)[:200], **out}
        if added is not True:
            return {"status": "withdrawal_address", "why": "the card adding it is with the owner", **out,
                    **{k: added[k] for k in ("needsApproval", "key", "card", "check", "next", "messageFile") if k in added}}
        mine["withdrawalAddress"] = True
        save()

    note_ready(available)
    if available >= need_usd:
        if mine.get("sent") and not mine.get("refreshed"):
            # The deposit is credited: the Platforms row shows it now, not at the hourly sync.
            mine["refreshed"] = True
            save()
            refresh_platforms(owner)
        return {"status": "ready", **out}

    sent = mine.get("sent")
    if sent:
        out["depositUsd"] = sent["amount"]
        fate = _ledger_fate(sent["key"], sent.get("route", "trade"), since=sent["at"])
        if fate == "stale":
            # An earlier trade's row answered for this key: nothing of this one moved. A fresh key.
            mine.update(sent=None, attempt=int(mine.get("attempt") or 0) + 1)
            save()
            return {"status": "depositing", **out}
        if fate == "approval":
            return {"status": "deposit_card", **out}
        if fate == "waiting":
            return {"status": "depositing", **out}
        if fate == "again":
            mine.update(sent=None, attempt=int(mine.get("attempt") or 0) + 1)
            save()
            return {"status": "waiting_funds", **out}
        if fate == "dropped":
            return {"status": "deposit_failed", "why": "the deposit was declined or failed; nothing reached Ondo", **out}
        if time.time() - float(sent["at"]) > READY_CREDIT_WAIT_S:
            return {"status": "short", **out}
        return {"status": "crediting", **out}

    amount = (_positive(deposit, "--deposit") if deposit is not None
              else max(_ceil((need_usd - available) * READY_DEPOSIT_OVER, Decimal("0.01")), Decimal(1)))
    wallet = _duty_wallet(owner)
    if wallet is not None:
        return _deposit_from_duty_wallet(owner, key, amount, wallet, mine, save, out)
    # A chat, or a duty on the main wallet: one bridge straight to Ondo's address, which is a card.
    attempt = int(mine.get("attempt") or 0)
    send_key = _money_key(owner, key, "deposit", attempt)
    plan = deposit_plan(owner, _text(amount))
    transit_add(owner, "deposit", amount, send_key)
    got = _butler(deposit_argv(_text(amount), plan["chainId"], plan["depositAddress"], send_key), timeout=300)
    state, code = got.get("status"), got.get("code")
    out["depositUsd"] = float(amount)
    if code in READY_WAIT_CODES or state == "manual_signing_required" or (got and _placed(got) == "refused"):
        transit_forget(owner, send_key)
    elif got.get("tradeId"):
        _note_trade(owner, send_key, got["tradeId"])
    if not got or state in ("unknown_outcome", "not_found"):
        return {"status": "depositing", **out}  # nothing known: the same key goes again
    if code in READY_WAIT_CODES:
        mine["attempt"] = attempt + 1
        save()
        return {"status": "waiting_funds", **out}
    if (got.get("executed") or got.get("asked") or got.get("ok") or code == "IDEMPOTENT_IN_FLIGHT"
            or state in ("accepted", "executed", "manual_signing_required", "unknown")
            or code == "IDEMPOTENT_UNKNOWN_OUTCOME"):
        mine["sent"] = {"key": send_key, "amount": float(amount), "at": time.time()}
        save()
        return {"status": "deposit_card" if state == "manual_signing_required" else "depositing", **out}
    return {"status": "deposit_failed", "why": str(got.get("error") or got.get("message") or state or code or
                                                   "the send was refused")[:200], **out}


def _note_trade(owner, ref, trade_id):
    try:
        transit_update(owner, ref, tradeId=str(trade_id)[:120])
    except Refused:
        pass


def _placed(got):
    """An acp trade's or a wallet send's answer: `placed` (sent, or a card filed), `unknown`
    (nothing known, the same key goes again), `wait` (it filed nothing: the wallet lacks the
    money yet) or `refused`."""
    state, code = got.get("status"), got.get("code")
    if not got or state in ("unknown_outcome", "not_found"):
        return "unknown"
    if code in READY_WAIT_CODES:
        return "wait"
    if (got.get("executed") or got.get("asked") or got.get("ok") or code == "IDEMPOTENT_IN_FLIGHT"
            or state in ("accepted", "executed", "manual_signing_required", "unknown", "replayed")
            or code == "IDEMPOTENT_UNKNOWN_OUTCOME"):
        return "placed"
    return "refused"


def _why(got, fallback):
    return str(got.get("error") or got.get("message") or got.get("status") or got.get("code") or fallback)[:200]


def _duty_wallet(owner):
    """The duty's own Butler wallet behind `owner`, with its live balances; None anywhere else
    (a chat, or a duty on the owner's main wallet)."""
    if not IN_DUTY or ON_MAIN:
        return None
    got = _butler(["bevo-wallet", "list", "--fresh", "--json"])
    for w in got.get("wallets") or []:
        if str(w.get("address") or "").lower() == owner and w.get("boundDutyId") and w.get("status") != "archived":
            return {**w, "readAt": time.time()}
    return None


def _usdc_held(wallet, chain_id):
    total = Decimal(0)
    for b in wallet.get("balances") or []:
        if str(b.get("symbol") or "").upper() == "USDC" and b.get("chainId") == chain_id:
            total += D(b.get("amount") or 0)
    return total


def _usdc_on(wallet, chain_id):
    return _floor(_usdc_held(wallet, chain_id), Decimal("0.01"))


def _deposit_from_duty_wallet(owner, key, amount, wallet, mine, save, out):
    """A duty's own wallet moves its money in with no card: a send from its wallet to any address
    runs hands-free (bevo-server, 2026-10-13), where an acp trade naming another --recipient
    always asks. So the funding card's USDC on Base is first bridged to the wallet's OWN address on
    Ethereum, and Ethereum USDC is then sent to Ondo's deposit address."""
    bridge = mine.get("bridge")
    if bridge:
        fate = _ledger_fate(bridge["key"], since=bridge["at"])
        if fate == "stale":
            mine.update(bridge=None, attempt=int(mine.get("attempt") or 0) + 1)
            save()
            return {"status": "bridging", **out}
        if fate == "approval":
            return {"status": "deposit_card", **out}
        if fate == "dropped":
            return {"status": "deposit_failed", "why": "the move to Ethereum was declined or failed", **out}
        if fate == "again":
            mine.update(bridge=None, attempt=int(mine.get("attempt") or 0) + 1)
            save()
            return {"status": "waiting_funds", **out}
        if fate == "waiting":
            return {"status": "bridging", **out}
    eth = _usdc_on(wallet, 1)
    attempt = int(mine.get("attempt") or 0)
    if eth >= 1:
        send = min(amount, eth)
        plan = deposit_plan(owner, _text(send))
        send_key = _money_key(owner, key, "deposit", attempt)
        transit_add(owner, "deposit", send, send_key,
                    wallet={"balance": float(_usdc_held(wallet, 1)), "at": float(wallet.get("readAt") or time.time())})
        got = _butler(["bevo-wallet", "withdraw", "--wallet", str(wallet["walletId"]), "--amount", _text(send),
                       "--token", "usdc", "--to", plan["depositAddress"], "--chain-id", str(plan["chainId"]),
                       "--idempotency-key", send_key, "--json"], timeout=300)
        out["depositUsd"] = float(send)
        verdict = _placed(got)
        if verdict in ("wait", "refused") or got.get("status") == "manual_signing_required":
            transit_forget(owner, send_key)
        if verdict == "unknown":
            return {"status": "depositing", **out}
        if verdict == "wait":
            mine["attempt"] = attempt + 1
            save()
            return {"status": "waiting_funds", **out}
        if verdict == "refused":
            return {"status": "deposit_failed", "why": _why(got, "the send was refused"), **out}
        mine["sent"] = {"key": send_key, "route": "transfer", "amount": float(send), "at": time.time()}
        save()
        return {"status": "deposit_card" if got.get("status") == "manual_signing_required" else "depositing", **out}
    if bridge:
        return {"status": "bridging", **out}  # bridged: its USDC is still on its way to Ethereum
    base = _usdc_on(wallet, 8453)
    if base < 1:
        return {"status": "waiting_funds", **out}  # the funding card's USDC has not landed yet
    move = min(amount, base)
    bridge_key = _money_key(owner, key, "bridge", attempt)
    # `--wallet`: with none, acp trade spends from whichever wallet it takes as active, which need not
    # be this one, where the funding card's USDC sits. The send to Ondo below names it the same way.
    # A copy duty names no wallet: bevo-server runs a copy's setup bridge only from the wallet it picks,
    # the copy's own (409 copy_trade_unkeyed otherwise).
    pick = [] if copy_duty() or COPYING else ["--wallet", str(wallet["walletId"])]
    got = _butler(["acp", "trade", "--token-in", "usdc", "--amount-in", _text(move), "--token-out", "usdc",
                   "--chain-in", "8453", "--chain-out", "1", *pick, "--idempotency-key", bridge_key], timeout=300)
    if not got:
        # No answer at all means nothing was filed. A broken route would otherwise read `bridging`
        # on every tick for good, so after a few in a row the duty is told it failed.
        silent = int(mine.get("silent") or 0) + 1
        mine["silent"] = silent
        save()
        if silent >= BRIDGE_SILENT_MAX:
            return {"status": "deposit_failed",
                    "why": "the move from Base to Ethereum filed nothing (acp trade answered nothing)", **out}
        return {"status": "bridging", **out}
    if mine.get("silent"):
        mine["silent"] = 0
        save()
    verdict = _placed(got)
    if verdict == "unknown":
        return {"status": "bridging", **out}
    if verdict == "wait":
        mine["attempt"] = attempt + 1
        save()
        return {"status": "waiting_funds", **out}
    if verdict == "refused":
        return {"status": "deposit_failed", "why": _why(got, "the move to Ethereum was refused"), **out}
    mine["bridge"] = {"key": bridge_key, "amount": float(move), "at": time.time()}
    save()
    return {"status": "deposit_card" if got.get("status") == "manual_signing_required" else "bridging", **out}


def _fill_time(value):
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?", value)):
        t = float(value)
        return t / 1000 if t > 1e11 else t
    try:
        import datetime
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def position(owner, symbol, since=None):
    """One market's position, with its result worked out: `pnlPctOfMargin` (the unrealised result
    on the owner's own money) and `movePct` (the price move in the position's favour). With
    `since` (unix seconds), the fills since then as `realizedSince`."""
    name = _pair(symbol)["market"]
    held = next((p for p in _positions(owner) if p["market"] == name), None)
    out = {"market": name, "held": held is not None}
    if held:
        row = _position_row(held)
        entry, mark, size = D(held["averageEntryPrice"]), D(held["markPrice"]), abs(D(held["netQuantity"]))
        lev = D(held.get("leverage") or 1)
        sign = 1 if held["direction"] == "long" else -1
        if entry > 0 and size > 0:
            row["pnlPctOfMargin"] = float(round(D(held["unrealizedPnl"]) / (entry * size / lev) * 100, 4))
            row["movePct"] = float(round((mark - entry) / entry * 100 * sign, 4))
        out.update(row)
    if since is not None:
        start = float(since)
        pnl = fee = size_closed = Decimal(0)
        count = 0
        for f in call(owner, "GET", f"/v1/perps/fills?limit=100&market={urllib.parse.quote(name)}") or []:
            at = _fill_time(f.get("time"))
            if at is None or at < start:
                continue
            count += 1
            pnl += D(f.get("pnl") or 0)
            fee += D(f.get("fee") or 0) - D(f.get("feeRebate") or 0)
            if D(f.get("pnl") or 0) != 0:
                size_closed += D(f.get("size") or 0)
        out["realizedSince"] = {"fills": count, "realizedPnlUsd": float(pnl), "feesUsd": float(fee),
                                "closedSize": float(size_closed)}
    return out


def _pct_stops(side, base, lev, pair, stop_loss_pct, take_profit_pct, pct_of):
    """Stop and target prices from percents, measured from the expected fill price: on the
    owner's own money (margin, so a price move of pct / leverage) or on the price."""
    step = D(pair["quoteIncrement"])
    scale = lev if pct_of == "margin" else Decimal(1)
    sign = 1 if side == "buy" else -1
    out = {}
    if stop_loss_pct is not None:
        move = _positive(stop_loss_pct, "--stop-loss-pct") / 100 / scale
        if move >= 1:
            raise Refused("that stop is at or past zero; nothing was sent")
        out["stop_loss"] = _text(_floor(base * (1 - sign * move), step))
    if take_profit_pct is not None:
        move = _positive(take_profit_pct, "--take-profit-pct") / 100 / scale
        if sign < 0 and move >= 1:
            raise Refused("that target is at or past zero; nothing was sent")
        out["take_profit"] = _text(_floor(base * (1 + sign * move), step))
    return out


def open_for(owner, a):
    """`open --margin` (or `--usd`): quote and open in one step, with stops as percents if given.
    A key that already placed its order answers that order, replayed, before anything is quoted."""
    if [a.margin, a.usd].count(None) != 1:
        raise Refused("give one of --margin or --usd, or --size with --worst-price")
    if (a.stop_loss_pct is not None and a.stop_loss is not None) or (
            a.take_profit_pct is not None and a.take_profit is not None):
        raise Refused("give a stop or target as a price or as a percent, not both")
    existing = _order_by_key(owner, _client_id(a.key))
    if existing:
        row = _settled(owner, existing, a.limit is None or a.ioc)
        row.update({"replayed": True, "note": "this key already placed this order; nothing new was sent"})
        return row
    q = quote(owner, a.market, a.side, a.usd, a.margin, a.leverage, a.limit, None, None, a.slippage)
    if not q.get("tradeable"):
        raise Refused("not opened: " + "; ".join(q.get("reasons") or ["Ondo cannot take it now"]) + ". Nothing was sent")
    pair = _pair(q["market"])
    side = "buy" if a.side == "long" else "sell"
    stops = _pct_stops(side, D(str(q.get("limit_price") or q["price"])), D(q["leverage"]), pair,
                       a.stop_loss_pct, a.take_profit_pct, a.pct_of)
    stop_loss, take_profit = stops.get("stop_loss", a.stop_loss), stops.get("take_profit", a.take_profit)
    liq = q.get("liquidation_price_est")
    warnings = list(q.get("warnings") or [])
    if stop_loss is not None and liq is not None and (
            (D(stop_loss) <= D(str(liq))) if side == "buy" else (D(stop_loss) >= D(str(liq)))):
        warnings.append(f"a stop at {stop_loss} is past the estimated liquidation price ({liq}): Ondo may liquidate "
                        "the position before it triggers")
    out = open_position(owner, q["market"], a.side, _text(D(str(q["size"]))), str(q["leverage"]),
                        None if a.limit is not None else _text(D(str(q["worst_price"]))), a.limit, a.post_only,
                        stop_loss, take_profit, a.key, place=False, ioc=a.ioc)
    if warnings and isinstance(out, dict) and out.get("needsApproval"):
        out["warnings"] = warnings
    return out


def _hands_free(owner, prepared):
    """In a duty, ask the duty's own wallet for the approval at once and carry the action out
    when it signs. A duty whose wallet does not sign by itself leaves the card with the owner."""
    with open(prepared["typedDataFile"]) as f:
        typed = f.read()
    with open(prepared["readingFile"]) as f:
        reading = f.read()
    got = _butler(["bevo-wallet", "sign-typed-data", "--data", typed, "--chain-id", str(APPROVAL_CHAIN),
                   "--purpose", prepared["purpose"], "--reading", reading, "--idempotency-key", prepared["key"],
                   "--auto-execute"])
    if got.get("status") == "signed" and got.get("signature"):
        return confirm(owner, prepared["key"], got["signature"])
    return {**prepared, "filed": True,
            "next": "This duty's wallet does not sign by itself, so its card is now with the owner: do not run "
                    "`card`. Say so and stop. Once `check` answers confirmed, run `confirm` with its "
                    "approvalOutcome.signature in place of <SIGNATURE>"}


TRANSFER_FINAL = ("complete", "confirmed", "credited", "failed", "cancelled", "rejected", "expired")
WITHDRAW_NEVER_SENT_S = 900
WITHDRAW_UNRECORDED_S = 86400


def _withdrawal_cards(owner, client_id, now):
    out = []
    try:
        names = os.listdir(HOME)
    except OSError:
        return out
    for name in sorted(names):
        if not (name.startswith("pending-") and name.endswith(".json")):
            continue
        card = _read_json(os.path.join(HOME, name))
        if (not isinstance(card, dict) or card.get("do") != "withdraw" or card.get("owner") != owner
                or card.get("key") == client_id or int(card.get("deadline") or 0) <= now):
            continue
        try:
            usd = json.loads(card.get("details") or "{}").get("amount")
        except ValueError:
            usd = None
        out.append({"key": card.get("rawKey") or card.get("key"), "amount": usd,
                    "minutes": max(int((int(card["deadline"]) - now) // 60), 1)})
    return out


def _withdrawals_on_way(owner, ref, now):
    rows = call(owner, "GET", "/v1/wallet/withdrawals") or []
    rows = rows if isinstance(rows, list) else []
    used, out = set(), []
    for rec in transit_records(owner):
        if rec["kind"] != "withdrawal" or rec["ref"] == ref:
            continue
        hit = next((i for i, w in enumerate(rows)
                    if rec.get("id") and str(w.get("withdrawal_id")) == str(rec["id"])), None)
        if hit is not None:
            used.add(hit)
            state = transfer_status(rows[hit].get("status"))
        else:
            try:
                got = call(owner, "POST", "/v1/get_withdrawal_status", {"customer_withdrawal_id": rec["ref"]}) or {}
            except ApiError as e:
                if "not_found" in e.code and now - float(rec.get("at") or 0) > WITHDRAW_NEVER_SENT_S:
                    continue
                if "not_found" not in e.code:
                    raise
                got = {}
            state = transfer_status(got.get("withdrawal_status")) if got else None
            row = next((i for i, w in enumerate(rows)
                        if got.get("withdrawal_id") and str(w.get("withdrawal_id")) == str(got["withdrawal_id"])), None)
            if row is not None:
                used.add(row)
        if state in TRANSFER_FINAL:
            continue
        out.append({"usd": D(rec["usd"]), "at": float(rec.get("at") or now), "id": rec.get("id")})
    for i, w in enumerate(rows):
        at = _fill_time(w.get("time"))
        if i in used or transfer_status(w.get("status")) in TRANSFER_FINAL:
            continue
        if at is not None and now - at > WITHDRAW_UNRECORDED_S:
            continue
        out.append({"usd": abs(D(w.get("size") or 0)), "at": at or now, "id": w.get("withdrawal_id")})
    return out


def other_withdrawal(owner, client_id, another, now=None):
    now = time.time() if now is None else now
    for card in _withdrawal_cards(owner, client_id, now):
        raise Refused(f"a withdrawal of {card['amount']} USDC already waits for its card (--key {card['key']}): run "
                      f"that card's own `check` and `confirm`, or let it lapse in {card['minutes']} minutes. Nothing "
                      "new was prepared")
    if another:
        return
    on_way = _withdrawals_on_way(owner, client_id, now)
    if on_way:
        said = "; ".join(f"{_money(w['usd'])} at {time.strftime('%H:%M', time.gmtime(w['at']))} UTC"
                         + (f" (Ondo withdrawal {w['id']})" if w.get("id") else "") for w in on_way)
        raise Refused(f"a withdrawal already left Ondo and has not landed yet: {said}. Ondo's balance can show it "
                      "late. Nothing new was prepared: a second withdrawal only on the owner's own ask after hearing "
                      "this, with --another")


def withdraw(owner, amount, network, key, place=True, another=False):
    # Before the wallet approves anything: the key (made now if the session is live), and for the
    # first withdrawal the session too, as only the session can add the withdrawal address.
    _api_key(owner)
    if not _is_withdrawal_address(owner):
        _session_token(owner)
    everything = amount is None
    usdc = None if everything else _positive(amount, "--amount")
    if usdc is not None and usdc != _floor(usdc, USDC_STEP):
        raise Refused("give --amount to at most 6 decimals, USDC's own, or --all")
    net = _network(network)
    wid = _client_id(key)
    try:
        prior = call(owner, "POST", "/v1/get_withdrawal_status", {"customer_withdrawal_id": wid})
    except ApiError:
        prior = None
    if prior and prior.get("withdrawal_id"):
        return {"replayed": True, "withdrawalId": prior["withdrawal_id"], "status": prior.get("withdrawal_status"),
                "txid": prior.get("txid"), "note": "this key already filed this withdrawal; nothing new was sent"}
    acct = call(owner, "GET", "/v1/account")
    free = D(call(owner, "GET", "/v1/perps/balance")["withdrawableMargin"])
    fee = D(acct.get("withdrawalFeeUSD") or 0)
    # Ondo takes its fee on top of the amount (live: 8.83 against 9.825888 was refused as needing 9.83).
    most = _floor(max(free - fee, Decimal(0)), USDC_STEP)
    if everything:
        if most <= 0:
            raise Refused(f"nothing can be withdrawn now: {_text(free)} USDC is free and Ondo's {_money(fee)} fee "
                          "comes on top of any withdrawal")
        usdc = most
    if usdc > most:
        raise Refused(f"at most {_text(most)} USDC can be withdrawn now: {_money(_floor(free, Decimal('0.01')))} is "
                      f"free and Ondo takes its {_money(fee)} fee on top. Anything else backs open positions or is "
                      "unrealised profit")
    if not place:
        other_withdrawal(owner, wid, another)
        reading = {_say("l_fee"): _say("v_fee", fee=_money(fee))}
        if not _is_withdrawal_address(owner):
            reading[_say("l_first")] = _say("v_first")
        return prepare(owner, "withdraw", {"amount": _text(usdc), "network": net}, key,
                       _say("p_withdraw", amount=_text(usdc)), reading)
    ready = _ensure_withdrawal_address(owner)
    if ready is not True:
        return ready
    body = {"customer_withdrawal_id": wid, "symbol": "USDC", "network": net, "amount": _text(usdc),
            "address": checksum(owner), "from": {"id": str(acct.get("accountID")), "wallet": "margin"}}
    read_at = time.time()
    held = wallet_usdc(owner)
    transit_add(owner, "withdrawal", usdc, wid, wallet={"balance": float(held), "at": read_at})
    try:
        got = call(owner, "POST", "/v1/withdraw", body)
    except ApiError as e:
        if e.status < 500:
            transit_forget(owner, wid)
        if e.code in ("withdrawal_address_not_found", "withdrawal_try_later"):
            wait = acct.get("cooldownPeriodSecs")
            raise Refused(f"Ondo is not taking a withdrawal to the owner's wallet yet ({e.code}" +
                          (f", cooldown {wait}s" if wait else "") + "): a newly added address can have to wait. "
                          "Nothing was withdrawn; run the same `confirm` again later")
        raise
    transit_update(owner, wid, id=got.get("withdrawal_id"), txid=got.get("hash"))
    _expect_withdrawal(owner)
    return {"withdrawalId": got.get("withdrawal_id"), "status": got.get("withdrawal_status"), "amountUsd": float(usdc),
            "feeUsd": _f(acct.get("withdrawalFeeUSD")), "to": checksum(owner), "network": net,
            "chainId": CHAIN_IDS[net], "txid": got.get("hash"),
            "note": "the whole amount lands in the owner's wallet on this chain; Ondo's fee was taken on top. "
                    "`withdrawals` shows when"}


TRANSIT_KEEP_S = 30 * 86400


def transit_records(owner):
    """What this skill sent to or from Ondo for `owner` and has not seen land: one row per deposit or
    withdrawal, written before the send so the chat path and the teardown path share one record."""
    book = _read_json(TRANSIT_FILE)
    rows = book.get(owner) if isinstance(book, dict) else None
    return [r for r in rows if isinstance(r, dict) and r.get("kind") in ("deposit", "withdrawal") and r.get("ref")
            and D(r.get("usd") or 0) > 0] if isinstance(rows, list) else []


def _transit_edit(owner, change):
    try:
        with _Locked(TRANSIT_FILE + ".lock"):
            book = _read_json(TRANSIT_FILE)
            book = book if isinstance(book, dict) else {}
            now = time.time()
            for slot in list(book):
                rows = book[slot] if isinstance(book[slot], list) else []
                book[slot] = [r for r in rows if isinstance(r, dict) and now - float(r.get("at") or 0) <= TRANSIT_KEEP_S]
                if not book[slot]:
                    del book[slot]
            rows = change(book.get(owner, []))
            if rows:
                book[owner] = rows
            else:
                book.pop(owner, None)
            _write_private(TRANSIT_FILE, book)
    except OSError as e:
        raise Refused(f"the money in transit could not be recorded ({e}); nothing was sent")


def transit_add(owner, kind, usd, ref, source=None, **extra):
    row = {"kind": kind, "usd": _text(usd), "ref": str(ref), "at": time.time(), "source": source, **extra}
    _transit_edit(owner, lambda rows: [r for r in rows if r.get("ref") != row["ref"]] + [row])


def transit_update(owner, ref, **fields):
    _transit_edit(owner, lambda rows: [{**r, **fields} if r.get("ref") == str(ref) else r for r in rows])


def transit_forget(owner, ref=None, source=None, usd=None):
    def keep(r):
        if ref is not None:
            return r.get("ref") != str(ref)
        return not (r.get("source") == source and r.get("usd") == _text(usd))
    _transit_edit(owner, lambda rows: [r for r in rows if keep(r)])


# Ondo's list answers WITHDRAWAL_PENDING / WITHDRAWAL_SUCCESS (seen 2026-11-30), its withdraw call
# pending / complete / failure, and deposits pending / confirmed: one word for each outcome.
TRANSFER_STATUS = {"success": "complete", "completed": "complete", "failure": "failed", "canceled": "cancelled"}


def transfer_status(raw):
    word = re.sub(r"^(withdrawal|deposit)_", "", str(raw or "").strip().lower())
    return TRANSFER_STATUS.get(word, word)


def withdrawals(owner):
    rows = [{"amount": _f(w.get("size")), "coin": w.get("coin"), "status": transfer_status(w.get("status")),
             "time": w.get("time"),
             "chainId": w.get("chainId"), "to": w.get("address"), "feeUsd": _f(w.get("usdFee")), "txid": w.get("txid"),
             "withdrawalId": w.get("withdrawal_id")} for w in call(owner, "GET", "/v1/wallet/withdrawals") or []]
    # Ondo's list is its whole history in no documented order: newest first is ours to do.
    rows.sort(key=lambda r: _fill_time(r["time"]) or 0, reverse=True)
    _refresh_on_finished_withdrawals(owner, rows)
    return {"count": len(rows), "withdrawals": rows[:20]}


WITHDRAWAL_FINAL = ("complete", "failed", "cancelled")
# Only withdrawals this recent are compared and kept: an older one has long finished.
WITHDRAWAL_WINDOW_S = 30 * 86400


def _withdrawal_row_key(row):
    if row.get("withdrawalId"):
        return str(row["withdrawalId"])
    return f"{row.get('time')}:{row.get('amount')}:{str(row.get('to') or '').lower()}"


def _withdrawals_seen(owner, update):
    """Best effort, like the refresh it feeds: a file that cannot be written never fails the
    withdrawal or the read, and the hourly sync still covers it."""
    book = _read_json(WITHDRAWALS_FILE) or {}
    now = time.time()
    mine = book.get(owner)
    _prune_stale(book, now)
    book[owner] = {**update(mine), "at": now}
    try:
        _write_private(WITHDRAWALS_FILE, book)
    except OSError:
        pass


def _expect_withdrawal(owner):
    """A filed withdrawal makes the next `withdrawals` read compare, even on a wallet whose
    finished withdrawals were never read before (that first read would otherwise only record them)."""
    _withdrawals_seen(owner, lambda mine: mine if mine is not None else {"seen": []})


def _refresh_on_finished_withdrawals(owner, rows):
    """Refresh the Platforms row once when a withdrawal finishes at Ondo: the refresh at `confirm`
    runs while it is still pending. The first read for a wallet with nothing filed here only
    records what is already finished, so old withdrawals refresh nothing."""
    since = time.time() - WITHDRAWAL_WINDOW_S
    final = [_withdrawal_row_key(r) for r in rows if r["status"] in WITHDRAWAL_FINAL
             and (_fill_time(r["time"]) or since) >= since]
    fresh = []

    def update(mine):
        if mine is not None:
            seen = set(mine.get("seen") or [])
            fresh.extend(k for k in final if k not in seen)
        return {"seen": final}

    _withdrawals_seen(owner, update)
    if fresh:
        refresh_platforms(owner)


# ---- command line ---------------------------------------------------------------

def main(argv):
    p = argparse.ArgumentParser(prog="ondo.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("markets")
    m.add_argument("--kind", help="Stock, ETF, Index, Commodity, Crypto, FX or Pre-IPO")
    m.add_argument("--search")
    one = sub.add_parser("market")
    one.add_argument("--market", required=True)
    fh = sub.add_parser("funding")
    fh.add_argument("--market", required=True)
    fh.add_argument("--hours", default="24", help=f"how many hourly payments back, up to {FUNDING_MAX_HOURS}")
    # Public reads need no owner, but the agent habitually passes one: accept it rather than fail.
    for s in (m, one, fh):
        s.add_argument("--owner", help=argparse.SUPPRESS)

    def owned(name):
        s = sub.add_parser(name)
        s.add_argument("--owner", help="the wallet in play; read from `bevo-wallet signer` when left out")
        return s

    for name in ("status", "account", "deposits", "withdrawals"):
        owned(name)
    wd = owned("wait-deposit")
    wd.add_argument("--amount", required=True, help="the dollars sent, as in the deposit card")
    wd.add_argument("--timeout", default=str(WAIT_TIMEOUT_S), help="seconds to wait at most")
    wd.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    wd.add_argument("--trade-id", help="the id `acp trade` answered for the deposit, when it gave one")
    owned("login").add_argument("--accept-terms", action="store_true")
    cf = owned("confirm")
    cf.add_argument("--key", required=True)
    cf.add_argument("--signature", required=True)
    q = owned("quote")
    o = owned("open")
    for s in (q, o):
        s.add_argument("--market", required=True)
        s.add_argument("--side", required=True, choices=["long", "short"])
        s.add_argument("--leverage", required=True)
        s.add_argument("--limit", help="rest at this price instead of filling now")
        s.add_argument("--stop-loss")
        s.add_argument("--take-profit")
    q.add_argument("--usd", help="the position's size in dollars")
    q.add_argument("--margin", help="the owner's own dollars in it; the position is this times the leverage")
    q.add_argument("--size", help="the position in the asset (0.3 NVDA), when that is how the owner said it")
    q.add_argument("--slippage", help=f"percent past the best price a fill may reach; {DEFAULT_SLIPPAGE_PCT} by default")
    o.add_argument("--size", help="the position in the asset; or --margin / --usd to quote and open in one step")
    o.add_argument("--margin", help="the owner's own dollars in it: quote and open in one step")
    o.add_argument("--usd", help="the position's size in dollars: quote and open in one step")
    o.add_argument("--slippage", help="with --margin / --usd: percent past the best price a fill may reach")
    o.add_argument("--stop-loss-pct", help="with --margin / --usd: the stop as a percent, measured as --pct-of says")
    o.add_argument("--take-profit-pct", help="with --margin / --usd: the target as a percent")
    o.add_argument("--pct-of", choices=["margin", "price"], default="margin",
                   help="margin: on the owner's own money (a price move of pct / leverage); price: the price move")
    o.add_argument("--worst-price")
    o.add_argument("--post-only", action="store_true")
    o.add_argument("--ioc", action="store_true", help="with --limit: fill what it can now, cancel the rest")
    o.add_argument("--key", required=True)
    c = owned("close")
    c.add_argument("--market", required=True)
    c.add_argument("--size", help="all of it by default")
    c.add_argument("--percent", help="this share of the position, as the owner said it (50 for half)")
    c.add_argument("--slippage")
    c.add_argument("--limit", help="rest a reduce-only close at this price instead of closing now")
    c.add_argument("--key", required=True)
    od = owned("order")
    od.add_argument("--order-id")
    od.add_argument("--key")
    cn = owned("cancel")
    cn.add_argument("--order-id")
    cn.add_argument("--order-ids", help="comma-separated, cancelled together")
    cn.add_argument("--all", action="store_true", help="every resting order, or only --market's")
    cn.add_argument("--market")
    cn.add_argument("--key", required=True)
    bo = owned("open-batch")
    bo.add_argument("--orders", help=f"the JSON list of 1 to {BATCH_MAX} orders itself, quoted")
    bo.add_argument("--orders-file", help="or a file holding that list")
    bo.add_argument("--key", required=True)
    tw = owned("twap")
    tw.add_argument("--market", required=True)
    tw.add_argument("--side", required=True, choices=["long", "short"])
    tw.add_argument("--size", required=True)
    tw.add_argument("--minutes", required=True)
    tw.add_argument("--every", required=True, help="seconds between child orders")
    tw.add_argument("--price-limit", required=True, help="the most a buy pays, the least a sell takes")
    tw.add_argument("--leverage")
    tw.add_argument("--reduce-only", action="store_true")
    tw.add_argument("--key", required=True)
    owned("twap-status").add_argument("--id")
    tc = owned("twap-cancel")
    tc.add_argument("--id", required=True)
    tc.add_argument("--key", required=True)
    st = owned("stops")
    st.add_argument("--key", required=True)
    st.add_argument("--market", required=True)
    st.add_argument("--stop-loss")
    st.add_argument("--take-profit")
    st.add_argument("--clear", action="store_true")
    st.add_argument("--quantity", help="cover only this much of the position")
    st.add_argument("--percent", help="cover this share of the position (50 for half)")
    fl = owned("fills")
    fl.add_argument("--market")
    fl.add_argument("--limit", type=int, default=20)
    owned("deposit-plan").add_argument("--amount", required=True)
    rd = owned("ready")
    rd.add_argument("--need", required=True, help="dollars the next open needs free in the account")
    rd.add_argument("--deposit", help="what to send in when short; the shortfall plus 3%% by default")
    rd.add_argument("--key", required=True, help="the duty's own key for this setup; one deposit per key, ever")
    rd.add_argument("--accept-terms", action="store_true")
    ps = owned("position")
    ps.add_argument("--market", required=True)
    ps.add_argument("--since", help="unix seconds: add the fills since then (realizedSince)")
    wd = owned("withdraw")
    wd.add_argument("--amount", help="USDC, to 6 decimals")
    wd.add_argument("--all", action="store_true", help="all that can go now, less Ondo's fee on top")
    wd.add_argument("--key", required=True)
    wd.add_argument("--another", action="store_true",
                    help="a second withdrawal while an earlier one is on its way, only on the owner's own ask")
    a = p.parse_args(argv)

    if a.cmd == "markets":
        return markets(a.kind, a.search)
    if a.cmd == "market":
        return market(a.market)
    if a.cmd == "funding":
        return funding_history(a.market, a.hours)
    owner = _owner(a.owner)
    out = _run(a, owner)
    if IN_DUTY and a.cmd in ("status", "ready"):
        out["walletScope"] = "main" if ON_MAIN else "duty"
        if ON_MAIN:
            out["mainWallet"] = ("This duty trades the owner's own Ondo account from their main wallet: say so in "
                                 "the duty's first note (references/duty.md, On the main wallet)")
    if IN_DUTY and out.get("needsApproval") and out.get("typedDataFile"):
        out = _hands_free(owner, out)
    if out.get("done") and out.get("action") in BALANCE_ACTIONS and not out.get("replayed"):
        refresh_platforms(owner)
    return out


def _run(a, owner):
    if a.cmd == "status":
        return key_status(owner)
    if a.cmd == "login":
        return login(owner, a.accept_terms)
    if a.cmd == "confirm":
        return confirm(owner, a.key, a.signature)
    if a.cmd == "account":
        return account(owner)
    if a.cmd == "quote":
        return quote(owner, a.market, a.side, a.usd, a.margin, a.leverage, a.limit, a.stop_loss, a.take_profit, a.slippage,
                     a.size)
    if a.cmd == "open" and a.size is None:
        return open_for(owner, a)
    if a.cmd == "open":
        if a.margin is not None or a.usd is not None or a.stop_loss_pct is not None or a.take_profit_pct is not None:
            raise Refused("--margin, --usd and the percent stops replace --size and --worst-price; give one way")
        return open_position(owner, a.market, a.side, a.size, a.leverage, a.worst_price, a.limit, a.post_only,
                             a.stop_loss, a.take_profit, a.key, place=False, ioc=a.ioc)
    if a.cmd == "close":
        if a.limit is not None and a.slippage is not None:
            raise Refused("--limit rests at your price; --slippage is for closing now. Give one")
        return close_position(owner, a.market, a.size, a.slippage, a.key, place=False, limit=a.limit, percent=a.percent)
    if a.cmd == "order":
        if bool(a.order_id) == bool(a.key):
            raise Refused("give exactly one of --order-id or --key")
        return order(owner, a.order_id, a.key)
    if a.cmd == "cancel":
        if a.order_id and not (a.all or a.order_ids):
            return cancel_prepare(owner, a.order_id, a.key)
        if a.order_id:
            raise Refused("--order-id cancels one order; it does not go with --all or --order-ids")
        if a.market and not a.all and not a.order_ids:
            return cancel_on_market(owner, a.market, a.key)
        return cancel_many(owner, a.all, a.market, a.order_ids, a.key, place=False)
    if a.cmd == "open-batch":
        if (a.orders is None) == (a.orders_file is None):
            raise Refused("give the orders with --orders '<JSON list>' (or --orders-file <path>), once")
        try:
            if a.orders is not None:
                orders = json.loads(a.orders)
            else:
                with open(os.path.expanduser(a.orders_file)) as f:
                    orders = json.load(f)
        except (OSError, ValueError) as e:
            raise Refused(f"cannot read the orders: {e}")
        return batch_open(owner, orders, a.key, place=False)
    if a.cmd == "twap":
        if not a.reduce_only and a.leverage is None:
            raise Refused("--leverage is required, unless --reduce-only")
        return twap(owner, a.market, a.side, a.size, a.minutes, a.every, a.price_limit, a.leverage, a.reduce_only,
                    a.key, place=False)
    if a.cmd == "twap-status":
        return twap_status(owner, a.id)
    if a.cmd == "twap-cancel":
        return twap_cancel(owner, a.id, a.key, place=False)
    if a.cmd == "stops":
        return set_stops(owner, a.market, a.stop_loss, a.take_profit, a.clear, a.key, place=False,
                         quantity=a.quantity, percent=a.percent)
    if a.cmd == "fills":
        return fills(owner, a.market, a.limit)
    if a.cmd == "deposit-plan":
        return deposit_plan(owner, a.amount)
    if a.cmd == "deposits":
        return deposits(owner)
    if a.cmd == "wait-deposit":
        if a.foreground:
            return wait_deposit(owner, a.amount, a.timeout)
        return wait_deposit_start(owner, a.amount, a.timeout, a.trade_id)
    if a.cmd == "ready":
        return ready(owner, a.need, a.deposit, a.key, a.accept_terms)
    if a.cmd == "position":
        return position(owner, a.market, a.since)
    if a.cmd == "withdraw":
        if bool(a.amount) == a.all:
            raise Refused("withdraw takes exactly one of --amount <USDC> or --all")
        return withdraw(owner, a.amount, None, a.key, place=False, another=a.another)
    if a.cmd == "withdrawals":
        return withdrawals(owner)
    raise Refused(f"unknown command {a.cmd}")


def cli(argv, write=print):
    """One command's answer as one JSON object, in the skill envelope a duty's `bevo.run` reads:
    `ok` first, so a step word in `status` ("ready", "depositing", an order's "open") is never
    taken for a failure; a refusal is `{"ok": false, "error": {...}}` on stdout as well as its
    `error:` line on stderr, with exit 1."""
    try:
        out = main(argv)
    except Refused as e:
        write(json.dumps({"ok": False, "error": {"code": "refused", "message": str(e)}}))
        sys.stderr.write(f"error: {e}\n")
        return 1
    write(json.dumps({"ok": True, **out} if isinstance(out, dict) else {"ok": True, "data": out}))
    return 0


COPY_COMMANDS = ("copy-setup", "copy", "copy-watch", "copy-grant")

if __name__ == "__main__":
    if sys.argv[1:2] and sys.argv[1] in COPY_COMMANDS:
        # The copy contract runs every command through the entry script; they live in copytrade.py.
        sys.dont_write_bytecode = True
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import copytrade
        sys.exit(copytrade.cli(sys.argv[1:]))
    sys.exit(cli(sys.argv[1:]))

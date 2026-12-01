"""Test stand-ins for what the helper reaches outside itself: signing with a wallet key held
in the test, `LocalVault` (session.mjs, answered from memory) and `FakeButler` (Butler's own
commands: which wallet signs, a card's outcome, a duty's wallet signing at once).

Never published (the hub ships SKILL.md, references/ and scripts/). To run the helper by hand
with no Butler, point it at dev-signer.mjs instead (see its header).
"""
import hashlib
import hmac
import importlib.util
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("ondo", HERE.parent / "scripts" / "ondo.py")
ondo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ondo)


def address_of(private_key: int) -> str:
    return ondo._address_of_point(ondo._mul(private_key, ondo._G))


def _rfc6979_k(private_key: int, digest: bytes) -> int:
    x = private_key.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % ondo._N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < ondo._N:
            return cand
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_digest(private_key: int, digest: bytes) -> str:
    z = int.from_bytes(digest, "big")
    k = _rfc6979_k(private_key, digest)
    point = ondo._mul(k, ondo._G)
    r = point[0] % ondo._N
    s = pow(k, -1, ondo._N) * (z + r * private_key) % ondo._N
    parity = point[1] & 1
    if s > ondo._N // 2:
        s, parity = ondo._N - s, parity ^ 1
    return "0x%064x%064x%02x" % (r, s, 27 + parity)


class LocalVault:
    """session.mjs's two commands, answered from memory, one session per wallet and environment."""

    def __init__(self):
        self.items = {}
        self.reads = 0
        self.set_args = []

    def __call__(self, cmd, owner, *args, send=None):
        session = self.items.setdefault(owner, {}).setdefault("session", {})
        if cmd == "read":
            self.reads += 1
            return {"ok": True, "session": json.loads(json.dumps(session))}
        if cmd == "set":
            self.set_args.append(args)
            for name, value in json.loads(send).items():
                if value is None:
                    session.pop(name, None)
                else:
                    session[name] = value
            return {"ok": True}
        raise AssertionError(f"unknown vault command {cmd}")


class FakeButler:
    """The Butler commands the helper runs itself. `mod` is the helper under test and `key` the
    wallet in play. `auto` is a duty whose wallet signs by itself; otherwise a signature is a card
    in `cards` (idempotency key -> None while it waits, a signature once approved, or "rejected")."""

    def __init__(self, mod, key):
        self.mod = mod
        self.key = key
        self.auto = False
        self.scope = None
        self.cards = {}
        self.calls = []
        self.locale = None
        self.trades = []            # acp trade argv, in order
        self.ledger = {}            # idempotency key -> the trade ledger's row, as `bevo-read request --route trade`
        self.trade_answer = None    # a callable(argv) -> answer, to stand in for a refusal
        self.wallets = []           # `bevo-wallet list` rows: a duty's own wallet, with balances
        self.sends = []             # bevo-wallet withdraw argv, in order
        self.transfers = {}         # idempotency key -> the transfer ledger's row

    def approve(self, waiting, key=None):
        with open(waiting["messageFile"]) as f:
            self.cards[waiting["key"]] = sign_digest(key or self.key, ondo.personal_digest(f.read()))

    def _signed(self, key, digest):
        if not self.auto:
            self.cards[key] = None
            return {"status": "manual_signing_required", "ok": True, "idempotencyKey": key}
        return {"status": "signed", "ok": True, "signature": sign_digest(self.key, digest),
                "signer": address_of(self.key), "idempotencyKey": key}

    def __call__(self, argv, timeout=60):
        self.calls.append(argv)
        opt = lambda name: argv[argv.index(name) + 1]
        if argv[:2] == ["bevo-wallet", "signer"]:
            scope = self.scope or ("duty" if self.mod.IN_DUTY else "main")
            return {"signerWallet": address_of(self.key), "walletScope": scope,
                    "approval": "auto" if self.auto else "card"}
        if argv[:2] == ["bevo-read", "me"]:
            return {"user": {"locale": self.locale}}
        if argv[:2] == ["acp", "trade"]:
            self.trades.append(argv)
            key = opt("--idempotency-key")
            if self.trade_answer is not None:
                return self.trade_answer(argv)
            if key in self.ledger:
                return {"status": "replayed", "code": "IDEMPOTENT_IN_FLIGHT"}
            if self.auto:
                self.ledger[key] = {"state": "executed"}
                return {"status": "executed", "executed": True}
            self.ledger[key] = {"state": "manual", "approvalStatus": "pending"}
            return {"status": "manual_signing_required", "approvalId": len(self.ledger)}
        if argv[:2] == ["bevo-wallet", "list"]:
            return {"wallets": json.loads(json.dumps(self.wallets)), "count": len(self.wallets), "cap": 200}
        if argv[:2] == ["bevo-wallet", "withdraw"]:
            # A duty's own wallet sends to any address hands-free (bevo-server, 2026-10-13).
            self.sends.append(argv)
            key = opt("--idempotency-key")
            if key in self.transfers:
                return {"status": "replayed", "code": "IDEMPOTENT_IN_FLIGHT"}
            self.transfers[key] = {"state": "executed"}
            return {"status": "executed", "txHash": "0x" + "ab" * 32}
        if argv[:2] == ["bevo-read", "request"] and "--route" in argv and opt("--route") == "trade":
            return self.ledger.get(argv[2]) or {"state": "not_found"}
        if argv[:2] == ["bevo-read", "request"] and "--route" in argv and opt("--route") == "transfer":
            return self.transfers.get(argv[2]) or {"state": "not_found"}
        if argv[:2] == ["bevo-read", "request"]:
            # As Butler's server answers `bevo-read request`: the card's state is `approvalStatus`.
            if argv[2] not in self.cards:
                return {"status": "not_found"}
            card = self.cards[argv[2]]
            row = {"key": argv[2], "route": "execute", "state": "manual"}
            if card is None or card == "rejected":
                return {**row, "approvalStatus": card or "pending"}
            return {**row, "approvalStatus": "confirmed",
                    "approvalOutcome": {"signature": card, "signer": address_of(self.key)}}
        if argv[:3] == ["acp", "wallet", "sign-message"]:
            return self._signed(opt("--idempotency-key"), ondo.personal_digest(opt("--message")))
        if argv[:2] == ["bevo-wallet", "sign-typed-data"]:
            typed = json.loads(opt("--data"))
            return self._signed(opt("--idempotency-key"),
                                ondo.approval_digest(typed["message"], typed["domain"]["verifyingContract"].lower()))
        raise AssertionError(f"unexpected Butler command {argv[:3]}")

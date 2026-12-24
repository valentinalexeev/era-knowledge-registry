"""Key service: holds one key per skill version and releases it only as the contract allows.

    python -m keygate.service config.json

The service must run apart from ERA and the agents, with its own chain node. Whoever controls it can read every
skill whose package they can also obtain.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from .chain import ChainUnavailable, Registry
from .protocol import Message, deposit_context, release_context, seal, unseal

REQUEST_WINDOW = 60  # Seconds a signed request stays valid.
MAX_BODY = 16384


class Refused(Exception):
    pass


def _secret_file(path: Path) -> bytes:
    """Read a 32-byte secret, creating it on first use with access for the owner only."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        secret = path.read_bytes()
        if len(secret) != 32:
            raise SystemExit(f"{path} is damaged")
        return secret
    with os.fdopen(fd, "wb") as stream:
        secret = os.urandom(32)
        stream.write(secret)
    return secret


class KeyVault:
    """Keys at rest, encrypted under the service's master key, and the audit log."""

    def __init__(self, root: Path) -> None:
        self._master = ChaCha20Poly1305(_secret_file(root / "master.key"))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(root / "vault.sqlite", check_same_thread=False, isolation_level=None)
        self._db.executescript(
            """
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS keys(
                scope BLOB, content_hash BLOB, author TEXT, nonce BLOB, wrapped BLOB, destroyed_at INTEGER,
                PRIMARY KEY(scope, content_hash));
            CREATE TABLE IF NOT EXISTS audit(
                at INTEGER, action TEXT, account TEXT, scope TEXT, content_hash TEXT, outcome TEXT, block INTEGER);
            """
        )

    def _run(self, sql: str, *args) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def add(self, scope: bytes, content_hash: bytes, author: str, key: bytes) -> None:
        nonce = os.urandom(12)
        wrapped = self._master.encrypt(nonce, key, scope + content_hash)
        try:
            self._run("INSERT INTO keys VALUES(?,?,?,?,?,NULL)", scope, content_hash, author, nonce, wrapped)
        except sqlite3.IntegrityError as error:
            raise Refused("key_already_deposited") from error  # Also after destruction.

    def get(self, scope: bytes, content_hash: bytes) -> bytes:
        rows = self._run("SELECT nonce, wrapped FROM keys WHERE scope=? AND content_hash=?", scope, content_hash)
        if not rows or rows[0][1] is None:
            raise Refused("no_key")
        return self._master.decrypt(rows[0][0], rows[0][1], scope + content_hash)

    def live_hashes(self) -> list[bytes]:
        return [row[0] for row in self._run("SELECT DISTINCT content_hash FROM keys WHERE wrapped IS NOT NULL")]

    def destroy(self, content_hash: bytes) -> None:
        self._run(
            "UPDATE keys SET nonce=NULL, wrapped=NULL, destroyed_at=? WHERE content_hash=? AND wrapped IS NOT NULL",
            int(time.time()), content_hash,
        )

    def log(self, action: str, account: str, scope: bytes, content_hash: bytes, outcome: str, block: int | None) -> None:
        self._run(
            "INSERT INTO audit VALUES(?,?,?,?,?,?,?)",
            int(time.time()), action, account, scope.hex(), content_hash.hex(), outcome, block,
        )


class KeyService:
    def __init__(self, config_path: str | Path) -> None:
        self.config_path = Path(config_path)
        config = self._config()
        self.registry = Registry(
            config["rpc"], config["registry"],
            confirmations=config["confirmations"], max_block_age=config["max_block_age"],
        )
        root = Path(config["data_dir"])
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.vault = KeyVault(root)
        self._identity = X25519PrivateKey.from_private_bytes(_secret_file(root / "identity.key"))
        self.public_key = self._identity.public_key().public_bytes_raw()
        self.chain_id = self.registry.chain_id()

    def _config(self) -> dict:
        return json.loads(self.config_path.read_text())

    def _is_reader(self, scope: bytes, account: str) -> bool:
        """Read from the file each time, so that removing an agent takes effect at once."""
        readers = self._config()["readers"].get("0x" + scope.hex(), [])
        return account.lower() in {reader.lower() for reader in readers}

    def _authenticate(self, kind: str, body: object) -> tuple[Message, str]:
        """Return the message and the account that signed it. The account is never taken from the request."""
        try:
            message = Message.from_json(kind, body["message"], self.chain_id, self.registry.address)
            account = message.signer(bytes.fromhex(body["signature"].removeprefix("0x")))
        except Exception as error:
            raise Refused("bad_request") from error
        if message.fields["service"] != self.public_key:
            raise Refused("wrong_service")
        if abs(time.time() - message.fields["issuedAt"]) > REQUEST_WINDOW:
            raise Refused("request_expired")
        return message, account

    def _audited(self, action: str, message: Message, account: str, work):
        scope, content_hash = message.fields["scope"], message.fields["contentHash"]
        block = None
        try:
            snap = self.registry.snapshot()
            block = snap.latest
            result = work(snap, scope, content_hash)
        except (Refused, ChainUnavailable) as error:
            self.vault.log(action, account, scope, content_hash, str(error), block)
            raise
        # Logged before the key leaves. If the log cannot be written, nothing is released.
        self.vault.log(action, account, scope, content_hash, "ok", block)
        return result

    def deposit(self, body: object) -> dict:
        message, account = self._authenticate("Deposit", body)

        def work(snap, scope, content_hash):
            if not self.registry.is_author(snap, scope, account):
                raise Refused("not_author")
            if self.registry.is_revoked(content_hash, snap.latest):
                raise Refused("revoked")
            try:
                key = unseal(message.fields["sealedKey"], self._identity, deposit_context(scope, content_hash))
            except ValueError as error:
                raise Refused("bad_request") from error
            if len(key) != 32:
                raise Refused("bad_request")
            self.vault.add(scope, content_hash, account, key)
            return {"deposited": True}

        return self._audited("deposit", message, account, work)

    def release(self, body: object) -> dict:
        message, account = self._authenticate("KeyRequest", body)
        purpose = message.fields["purpose"]
        if purpose not in ("use", "review"):
            raise Refused("bad_request")

        def work(snap, scope, content_hash):
            if purpose == "use":
                if not self._is_reader(scope, account):
                    raise Refused("not_a_reader")
                if not self.registry.is_approved(snap, scope, content_hash):
                    raise Refused("not_approved")
            elif not self.registry.may_review(snap, message.fields["itemId"], scope, content_hash, account):
                raise Refused("not_a_reviewer_of_an_open_item")
            key = self.vault.get(scope, content_hash)
            try:
                sealed = seal(key, message.fields["recipientKey"], release_context(message.digest))
            except ValueError as error:
                raise Refused("bad_request") from error
            return {"sealedKey": "0x" + sealed.hex()}

        return self._audited(purpose, message, account, work)

    def destroy_revoked(self) -> None:
        """Destroy keys of revoked content once the revocation is confirmed. Release stops before that."""
        snap = self.registry.snapshot()
        for content_hash in self.vault.live_hashes():
            if self.registry.is_revoked(content_hash, snap.confirmed):
                self.vault.destroy(content_hash)
                self.vault.log("destroy", "", b"", content_hash, "ok", snap.confirmed)

    def sweep_forever(self, interval: float) -> None:
        while True:
            try:
                self.destroy_revoked()
            except ChainUnavailable:
                pass  # Nothing is destroyed on an unknown state. Release is refused meanwhile.
            except Exception as error:
                print(f"sweep failed: {type(error).__name__}", file=sys.stderr, flush=True)
            time.sleep(interval)


def make_handler(service: KeyService) -> type[BaseHTTPRequestHandler]:
    routes = {"/deposit": service.deposit, "/key": service.release}

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def do_POST(self) -> None:
            route = routes.get(self.path)
            try:
                length = int(self.headers.get("Content-Length", 0))
                if route is None or not 0 < length <= MAX_BODY:
                    raise Refused("bad_request")
                status, reply = 200, route(json.loads(self.rfile.read(length)))
            except (Refused, ValueError) as error:
                status, reply = 403, {"error": str(error) if isinstance(error, Refused) else "bad_request"}
            except ChainUnavailable:
                status, reply = 503, {"error": "chain_unavailable"}
            except Exception as error:
                print(f"request failed: {type(error).__name__}", file=sys.stderr, flush=True)
                status, reply = 500, {"error": "internal"}
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args) -> None:
            pass  # The audit table is the log.

    return Handler


def main() -> None:
    service = KeyService(sys.argv[1])
    config = service._config()
    threading.Thread(target=service.sweep_forever, args=(config["sweep_seconds"],), daemon=True).start()
    server = ThreadingHTTPServer((config["host"], config["port"]), make_handler(service))
    # Agents need this public key. Give it to them through a channel you trust.
    print(json.dumps({"port": server.server_port, "public_key": "0x" + service.public_key.hex()}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

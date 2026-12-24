"""What runs beside each agent. The model sees only the text that SkillLoader returns, never a key."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from eth_account import Account

from .chain import ChainUnavailable, Registry
from .package import Comment, Package, PackageError, Skill, Store
from .protocol import ZERO32, Message, deposit_context, new_recipient, release_context, seal, unseal


class SkillRefused(Exception):
    """The skill must not reach the model."""


@dataclass(frozen=True)
class ServiceAddress:
    url: str
    public_key: bytes  # Obtained out of band, never from the service itself.


def post(service: ServiceAddress, path: str, message: Message, signature: bytes) -> dict:
    body = json.dumps({"message": message.to_json(), "signature": "0x" + signature.hex()}).encode()
    request = urllib.request.Request(service.url + path, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        raise SkillRefused(json.load(error)["error"]) from error
    except (OSError, ValueError) as error:
        raise SkillRefused("service_unavailable") from error


class KeyRequest:
    """One request for one key. It is built first and signed after, so that a wallet can hold the signing key."""

    def __init__(self, registry: Registry, service: ServiceAddress, package: Package, purpose: str, item_id: bytes) -> None:
        self.service, self.package = service, package
        self._private, public = new_recipient()  # New for every request, and never stored.
        self.message = Message("KeyRequest", {
            "purpose": purpose, "itemId": item_id, "scope": package.scope, "contentHash": package.content_hash,
            "recipientKey": public, "service": service.public_key, "issuedAt": int(time.time()),
        }, registry.chain_id(), registry.address)

    def fetch(self, signature: bytes) -> bytes:
        reply = post(self.service, "/key", self.message, signature)
        return unseal(bytes.fromhex(reply["sealedKey"][2:]), self._private, release_context(self.message.digest))


class _Client:
    def __init__(self, private_key: bytes, registry: Registry, service: ServiceAddress, store: Store, scope: bytes) -> None:
        self._key, self.registry, self.service, self.store, self.scope = private_key, registry, service, store, scope
        self.address = Account.from_key(private_key).address

    def _package(self, location: str) -> Package:
        package = self.store.get(location)
        # The scope comes from this agent's configuration. A package cannot choose an easier one.
        if package.scope != self.scope:
            raise SkillRefused("wrong_scope")
        return package

    def _fetch_key(self, package: Package, purpose: str, item_id: bytes) -> bytes:
        request = KeyRequest(self.registry, self.service, package, purpose, item_id)
        return request.fetch(request.message.sign(self._key))


class Author(_Client):
    def publish(self, skill: Skill) -> str:
        """Encrypt a skill under a new key, deposit the key and store the package. Returns its location."""
        key = os.urandom(32)
        package = Package.seal(skill, self.scope, key)
        message = Message("Deposit", {
            "scope": self.scope, "contentHash": skill.content_hash,
            "sealedKey": seal(key, self.service.public_key, deposit_context(self.scope, skill.content_hash)),
            "service": self.service.public_key, "issuedAt": int(time.time()),
        }, self.registry.chain_id(), self.registry.address)
        post(self.service, "/deposit", message, message.sign(self._key))
        return self.store.put(package)


class ReviewDesk(_Client):
    def open(self, location: str, item_id: bytes) -> Skill:
        """Open a pending skill for a reviewer or mandatory human who has a seat on the item."""
        try:
            package = self._package(location)
            return package.open(self._fetch_key(package, "review", item_id))
        except (ChainUnavailable, PackageError, ValueError) as error:
            raise SkillRefused(str(error)) from error

    def write_comment(self, location: str, item_id: bytes, text: str) -> bytes:
        """Store an encrypted comment and return the hash to sign in the review."""
        try:
            key = self._fetch_key(self._package(location), "review", item_id)
        except (ChainUnavailable, PackageError, ValueError) as error:
            raise SkillRefused(str(error)) from error
        comment_hash, comment = Comment.seal(text, item_id, key)
        self.store.put_comment(comment_hash, comment)
        return comment_hash


class SkillLoader(_Client):
    def load(self, location: str) -> Skill:
        """Return a skill only if this loader's own node shows it approved. Nothing is cached."""
        try:
            package = self._package(location)
            self._require_approved(package.content_hash)
            skill = package.open(self._fetch_key(package, "use", ZERO32))
            for dependency in skill.dependencies:
                self._require_approved(bytes.fromhex(dependency[2:]))
            return skill
        except (ChainUnavailable, PackageError, ValueError) as error:
            raise SkillRefused(str(error)) from error

    def _require_approved(self, content_hash: bytes) -> None:
        if not self.registry.is_approved(self.registry.snapshot(), self.scope, content_hash):
            raise SkillRefused("not_approved_on_chain")


class Agent:
    """A stand-in for an agent: `context` is what its model would see."""

    def __init__(self, name: str, loader: SkillLoader) -> None:
        self.name, self._loader, self.context = name, loader, []

    def learn(self, location: str) -> Skill:
        skill = self._loader.load(location)
        self.context.append(f"{skill.title}\n{skill.body}")
        return skill

    def new_session(self) -> None:
        self.context = []

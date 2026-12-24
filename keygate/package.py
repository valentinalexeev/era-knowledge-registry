"""The skill format, its hash, and its encrypted package.

The hash covers everything that affects behaviour, and a random salt so that short skills cannot be guessed from
the hash on the public chain.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from eth_utils import keccak

_HASH_DOMAIN = b"knowledge-registry/skill/v1\0"
_AAD_DOMAIN = b"knowledge-registry/package/v1\0"
_COMMENT_DOMAIN = b"knowledge-registry/comment/v1\0"


class PackageError(Exception):
    """The package is malformed, was altered, or does not hold the content it names."""


@dataclass(frozen=True)
class Skill:
    kind: str
    title: str
    body: str
    requirements: tuple[str, ...]  # Tools and environment the skill needs.
    dependencies: tuple[str, ...]  # Content hashes (0x...) of the exact skills it relies on.
    salt: str

    @classmethod
    def create(cls, kind: str, title: str, body: str, requirements=(), dependencies=()) -> Skill:
        return cls(kind, title, body, tuple(requirements), tuple(dependencies), secrets.token_hex(32))

    def to_bytes(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()

    @classmethod
    def from_bytes(cls, raw: bytes) -> Skill:
        try:
            data = json.loads(raw)
            skill = cls(**{**data, "requirements": tuple(data["requirements"]), "dependencies": tuple(data["dependencies"])})
            texts = (skill.kind, skill.title, skill.body, skill.salt, *skill.requirements, *skill.dependencies)
            valid = all(isinstance(t, str) for t in texts) and all(len(_hash_bytes(d)) == 32 for d in skill.dependencies)
        except (ValueError, TypeError, KeyError) as error:
            raise PackageError("malformed_skill") from error
        # One content has one encoding, so nothing can hide in duplicate or unknown fields.
        if not valid or skill.to_bytes() != raw:
            raise PackageError("malformed_skill")
        return skill

    @property
    def content_hash(self) -> bytes:
        return hash_content(self.to_bytes())


def _hash_bytes(text: str) -> bytes:
    if not text.startswith("0x"):
        raise ValueError("expected 0x")
    return bytes.fromhex(text[2:])


def hash_content(raw: bytes) -> bytes:
    return keccak(_HASH_DOMAIN + raw)


@dataclass(frozen=True)
class Package:
    scope: bytes
    content_hash: bytes
    nonce: bytes
    ciphertext: bytes

    @classmethod
    def seal(cls, skill: Skill, scope: bytes, key: bytes) -> Package:
        nonce, content_hash = os.urandom(12), skill.content_hash
        sealed = ChaCha20Poly1305(key).encrypt(nonce, skill.to_bytes(), _AAD_DOMAIN + scope + content_hash)
        return cls(scope, content_hash, nonce, sealed)

    def open(self, key: bytes) -> Skill:
        """Decrypt and prove that the text is the content that was approved."""
        try:
            raw = ChaCha20Poly1305(key).decrypt(self.nonce, self.ciphertext, _AAD_DOMAIN + self.scope + self.content_hash)
        except (InvalidTag, ValueError) as error:
            raise PackageError("cannot_decrypt") from error
        # The author chose the key and the label, so decryption alone does not prove the label is true.
        if hash_content(raw) != self.content_hash:
            raise PackageError("content_does_not_match_hash")
        return Skill.from_bytes(raw)


@dataclass(frozen=True)
class Comment:
    """A reviewer's written evidence. The contract holds only its hash.

    It is encrypted with the skill's own key, because a comment can quote a pending skill. Whoever can open the
    skill can read it.
    """

    nonce: bytes
    ciphertext: bytes

    @classmethod
    def seal(cls, text: str, item_id: bytes, key: bytes) -> tuple[bytes, Comment]:
        """Return the comment's hash and its encrypted form."""
        raw = json.dumps({"salt": secrets.token_hex(32), "text": text}).encode()
        nonce = os.urandom(12)
        return cls._hash(raw), cls(nonce, ChaCha20Poly1305(key).encrypt(nonce, raw, _COMMENT_DOMAIN + item_id))

    def open(self, item_id: bytes, key: bytes, expected_hash: bytes) -> str:
        try:
            raw = ChaCha20Poly1305(key).decrypt(self.nonce, self.ciphertext, _COMMENT_DOMAIN + item_id)
            if self._hash(raw) != expected_hash:
                raise PackageError("comment_does_not_match_hash")
            text = json.loads(raw)["text"]
        except (InvalidTag, ValueError, KeyError, TypeError) as error:
            raise PackageError("cannot_open_comment") from error
        if not isinstance(text, str):
            raise PackageError("cannot_open_comment")
        return text

    @staticmethod
    def _hash(raw: bytes) -> bytes:
        return keccak(_COMMENT_DOMAIN + raw)


class Store:
    """Shared storage. Anyone may know a location and read the file."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, package: Package) -> str:
        location = secrets.token_hex(16)
        self.write(location, package)
        return location

    def write(self, location: str, package: Package) -> None:
        fields = {name: value.hex() for name, value in asdict(package).items()}
        (self.root / f"{location}.json").write_text(json.dumps(fields))

    def find(self, scope: bytes, content_hash: bytes) -> list[str]:
        """Locations whose label names this content. The label is a claim until the package is opened."""
        found = []
        for path in sorted(self.root.glob("*.json")):
            try:
                package = self.get(path.stem)
            except PackageError:
                continue
            if (package.scope, package.content_hash) == (scope, content_hash):
                found.append(path.stem)
        return found

    def _pointer(self, name: str) -> Path:
        return self.root / "pointers" / f"{keccak(text=name).hex()}.json"

    def put_pointer(self, name: str, location: str) -> None:
        path = self._pointer(name)
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"location": location}))
        temporary.replace(path)

    def has_pointer(self, name: str) -> bool:
        return self._pointer(name).exists()

    def get_pointer(self, name: str) -> str:
        """Where a named item is stored. Readers must check that the content is what they asked for."""
        try:
            location = json.loads(self._pointer(name).read_text())["location"]
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise PackageError("no_approved_copy") from error
        if not isinstance(location, str):
            raise PackageError("no_approved_copy")
        return location

    def put_comment(self, comment_hash: bytes, comment: Comment) -> None:
        folder = self.root / "comments"
        folder.mkdir(exist_ok=True)
        (folder / f"{comment_hash.hex()}.json").write_text(json.dumps({k: v.hex() for k, v in asdict(comment).items()}))

    def get_comment(self, comment_hash: bytes) -> Comment:
        try:
            fields = json.loads((self.root / "comments" / f"{comment_hash.hex()}.json").read_text())
            return Comment(**{name: bytes.fromhex(value) for name, value in fields.items()})
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise PackageError("no_comment") from error

    def get(self, location: str) -> Package:
        if not location.isalnum():
            raise PackageError("bad_location")
        try:
            fields = json.loads((self.root / f"{location}.json").read_text())
            package = Package(**{name: bytes.fromhex(value) for name, value in fields.items()})
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise PackageError("malformed_package") from error
        if len(package.scope) != 32 or len(package.content_hash) != 32:
            raise PackageError("malformed_package")
        return package

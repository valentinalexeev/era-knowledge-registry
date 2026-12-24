"""Signed messages between agents and the key service, and the sealing of keys to one recipient.

Keys never travel in clear, so the exchange does not depend on the transport for secrecy.
"""

from __future__ import annotations

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from eth_account import Account
from eth_account.messages import _hash_eip191_message, encode_typed_data

_SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.CHACHA20_POLY1305)
ZERO32 = bytes(32)

# `service` is the service's public key: a request made to one service is worthless at another.
TYPES = {
    "KeyRequest": [
        ("purpose", "string"),  # "use" or "review"
        ("itemId", "bytes32"),  # The item under review, or zero.
        ("scope", "bytes32"),
        ("contentHash", "bytes32"),
        ("recipientKey", "bytes32"),
        ("service", "bytes32"),
        ("issuedAt", "uint256"),
    ],
    "Deposit": [
        ("scope", "bytes32"),
        ("contentHash", "bytes32"),
        ("sealedKey", "bytes"),
        ("service", "bytes32"),
        ("issuedAt", "uint256"),
    ],
}


_WITHDRAW = [
    ("scope", "bytes32"), ("contentHash", "bytes32"), ("policyId", "uint256"), ("round", "uint256"), ("deadline", "uint256"),
]
# Messages checked by the contract itself.
CONTRACT_TYPES = {
    "Propose": [
        ("scope", "bytes32"), ("contentHash", "bytes32"), ("parentHash", "bytes32"), ("policyId", "uint256"),
        ("attempt", "uint256"), ("deadline", "uint256"),
    ],
    "Decide": [("itemId", "bytes32"), ("approve", "bool"), ("reviewsDigest", "bytes32"), ("deadline", "uint256")],
    "Suspend": _WITHDRAW, "Revoke": _WITHDRAW, "Lift": _WITHDRAW,
}


def typed_data(domain: dict, kind: str, types: list[tuple[str, str]], fields: dict) -> dict:
    """The JSON a wallet expects for eth_signTypedData_v4."""

    def plain(value):
        if isinstance(value, bytes):
            return "0x" + value.hex()
        return str(value) if type(value) is int else value

    domain_types = [("name", "string"), ("version", "string"), ("chainId", "uint256"), ("verifyingContract", "address")]
    return {
        "types": {
            "EIP712Domain": [{"name": n, "type": t} for n, t in domain_types],
            kind: [{"name": n, "type": t} for n, t in types],
        },
        "primaryType": kind,
        "domain": domain,
        "message": {name: plain(value) for name, value in fields.items()},
    }


class Message:
    """A typed message bound to one chain and one registry."""

    def __init__(self, kind: str, fields: dict, chain_id: int, registry: str) -> None:
        self.kind, self.fields = kind, fields
        self.domain = {"name": "KnowledgeKeyService", "version": "1", "chainId": chain_id, "verifyingContract": registry}
        self.signable = encode_typed_data(
            self.domain,
            {kind: [{"name": name, "type": type_} for name, type_ in TYPES[kind]]},
            fields,
        )
        self.digest = bytes(_hash_eip191_message(self.signable))

    def sign(self, private_key: bytes) -> bytes:
        return bytes(Account.sign_message(self.signable, private_key).signature)

    def signer(self, signature: bytes) -> str:
        return Account.recover_message(self.signable, signature=signature)

    def for_wallet(self) -> dict:
        return typed_data(self.domain, self.kind, TYPES[self.kind], self.fields)

    def to_json(self) -> dict:
        return {k: "0x" + v.hex() if isinstance(v, bytes) else v for k, v in self.fields.items()}

    @classmethod
    def from_json(cls, kind: str, data: object, chain_id: int, registry: str) -> Message:
        if not isinstance(data, dict) or set(data) != {name for name, _ in TYPES[kind]}:
            raise ValueError("bad_fields")
        fields = {}
        for name, type_ in TYPES[kind]:
            value = data[name]
            if type_ == "uint256":
                valid = type(value) is int and 0 <= value < 2**64
            else:
                valid = isinstance(value, str)
            if valid and type_.startswith("bytes"):
                valid = value.startswith("0x")
                value = bytes.fromhex(value[2:])
                valid = valid and (type_ == "bytes" or len(value) == 32)
            if not valid:
                raise ValueError("bad_fields")
            fields[name] = value
        return cls(kind, fields, chain_id, registry)


def new_recipient() -> tuple[X25519PrivateKey, bytes]:
    private = X25519PrivateKey.generate()
    return private, private.public_key().public_bytes_raw()


def seal(secret: bytes, recipient: bytes, context: bytes) -> bytes:
    return _SUITE.encrypt(secret, X25519PublicKey.from_public_bytes(recipient), info=context)


def unseal(sealed: bytes, private: X25519PrivateKey, context: bytes) -> bytes:
    try:
        return _SUITE.decrypt(sealed, private, info=context)
    except InvalidTag as error:
        raise ValueError("cannot_unseal") from error


def deposit_context(scope: bytes, content_hash: bytes) -> bytes:
    return b"deposit\0" + scope + content_hash


def release_context(request_digest: bytes) -> bytes:
    """Binds a released key to the exact request, so that it cannot be passed off as the answer to another."""
    return b"release\0" + request_digest

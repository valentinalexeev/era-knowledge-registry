"""Read-only view of the KnowledgeRegistry that refuses to answer from a missing or stale node."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from web3 import HTTPProvider, Web3

ARTIFACT = Path(__file__).parent.parent / "out/KnowledgeRegistry.sol/KnowledgeRegistry.json"
PENDING, APPROVED = 1, 2
MANDATORY = 3
ITEM_FIELDS = (
    "scope", "content_hash", "parent_hash", "policy_id", "author", "closes_at", "status",
    "human_approvals", "required_reviews", "optional_reviews", "reviews_digest",
)


class ChainUnavailable(Exception):
    """The chain could not be checked. Callers must refuse, not assume."""


@dataclass(frozen=True)
class Snapshot:
    latest: int
    confirmed: int
    timestamp: int


class Registry:
    """`confirmations` guards against reorganisations. `max_block_age` detects a node that stopped following."""

    def __init__(self, rpc: str, address: str, *, confirmations: int, max_block_age: int) -> None:
        self.w3 = Web3(HTTPProvider(rpc, request_kwargs={"timeout": 5}))
        self.address = Web3.to_checksum_address(address)
        self.contract = self.w3.eth.contract(address=self.address, abi=json.loads(ARTIFACT.read_text())["abi"])
        self.confirmations, self.max_block_age = confirmations, max_block_age

    def _call(self, function, block: int):
        try:
            return function.call(block_identifier=block)
        except Exception as error:  # Any failure means the answer is unknown.
            raise ChainUnavailable("call_failed") from error

    def snapshot(self) -> Snapshot:
        try:
            block = self.w3.eth.get_block("latest")
        except Exception as error:
            raise ChainUnavailable("node_unreachable") from error
        if time.time() - block["timestamp"] > self.max_block_age:
            raise ChainUnavailable("node_is_stale")
        if block["number"] < self.confirmations:
            raise ChainUnavailable("not_enough_blocks")
        return Snapshot(block["number"], block["number"] - self.confirmations, block["timestamp"])

    def read(self, block: int, name: str, *args):
        """Call any view function of the contract at a block."""
        return self._call(getattr(self.contract.functions, name)(*args), block)

    def item(self, block: int, item_id: bytes) -> dict:
        return dict(zip(ITEM_FIELDS, self.read(block, "getItem", item_id)))

    def events(self, name: str, from_block: int, to_block: int, **filters) -> list:
        try:
            event = getattr(self.contract.events, name)()
            return event.get_logs(from_block=from_block, to_block=to_block, argument_filters=filters or None)
        except Exception as error:
            raise ChainUnavailable("logs_failed") from error

    def chain_id(self) -> int:
        try:
            return self.w3.eth.chain_id
        except Exception as error:
            raise ChainUnavailable("node_unreachable") from error

    def is_approved(self, snap: Snapshot, scope: bytes, content_hash: bytes) -> bool:
        """Approved in a confirmed block and not withdrawn since."""
        check = self.contract.functions.isApproved(scope, content_hash)
        return self._call(check, snap.latest) and self._call(check, snap.confirmed)

    def is_revoked(self, content_hash: bytes, block: int) -> bool:
        return self._call(self.contract.functions.isRevoked(content_hash), block)

    def is_author(self, snap: Snapshot, scope: bytes, account: str) -> bool:
        return self._call(self.contract.functions.isAuthor(scope, account), snap.latest)

    def may_review(self, snap: Snapshot, item_id: bytes, scope: bytes, content_hash: bytes, account: str) -> bool:
        """Whether the account has a seat for this open item, or is a human who can stop or resume this approved one."""
        item = self.item(snap.latest, item_id)
        if (item["scope"], item["content_hash"]) != (scope, content_hash):
            return False
        if self.is_open(snap, item):
            return self.read(snap.latest, "tierOf", item["policy_id"], account) != 0
        return item["status"] == APPROVED and not self.is_revoked(content_hash, snap.latest) and self.is_mandatory(snap, scope, account)

    def is_mandatory(self, snap: Snapshot, scope: bytes, account: str) -> bool:
        """Whether the account is a mandatory human in the scope's current policy."""
        return self.read(snap.latest, "tierOf", self.read(snap.latest, "currentPolicy", scope), account) == MANDATORY

    def is_open(self, snap: Snapshot, item: dict) -> bool:
        """Whether an item can still be decided."""
        at, content_hash = snap.latest, item["content_hash"]
        if item["status"] != PENDING or snap.timestamp > item["closes_at"]:
            return False
        if self.read(at, "currentPolicy", item["scope"]) != item["policy_id"]:
            return False
        if self.read(at, "getPolicy", item["policy_id"])[2]:  # distrusted
            return False
        return not self.read(at, "isRevoked", content_hash) and not self.read(at, "isRejected", content_hash)

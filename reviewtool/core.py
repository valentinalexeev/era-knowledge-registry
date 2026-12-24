"""What the review tool shows and what it lets a human sign.

Everything on screen comes from the human's own chain node or from text whose hash this tool has recomputed.
The tool never holds a decision key: a wallet signs, and the tool checks what came back before it sends anything.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak
from web3 import Web3

from keygate.chain import APPROVED, PENDING, ChainUnavailable, Registry
from keygate.client import KeyRequest, ServiceAddress, SkillRefused
from keygate.package import PackageError, Skill, Store
from keygate.protocol import CONTRACT_TYPES, typed_data

from .checks import Finding, check, segments
from .compare import SIMILAR, diff, similarity
from .history import History

TIERS = ("none", "optional", "required", "mandatory")
STATUSES = ("unknown", "pending", "approved", "rejected", "closed")
MAX_TEXT = 100_000
TICKET_SECONDS = 300

_REFUSALS = {
    "not_a_reviewer_of_an_open_item": "The key service says you have no seat on this skill, or that it can no longer be decided.",
    "no_key": "The key service has no key for this skill. The author must submit it again.",
    "request_expired": "The signature came too late, or this computer's clock is wrong. Try again.",
    "chain_unavailable": "The key service cannot check the chain right now. Try again later.",
    "service_unavailable": "The key service cannot be reached.",
    "content_does_not_match_hash": "The stored text is not the text that was proposed. Do not approve it.",
    "cannot_decrypt": "The stored file is damaged or was changed. Do not approve it.",
}


class ToolError(Exception):
    """Shown to the person as it is."""


@dataclass
class Opened:
    skill: Skill
    comments: dict[str, str | None]
    digest: bytes  # The set of required reviews that was on screen.
    at: float = field(default_factory=time.time)


def to_hex(value: bytes) -> str:
    return "0x" + value.hex()


class ReviewTool:
    def __init__(self, config: dict) -> None:
        self.registry = Registry(
            config["rpc"], config["registry"], confirmations=config["confirmations"], max_block_age=config["max_block_age"])
        self.service = ServiceAddress(config["service_url"], bytes.fromhex(config["service_public_key"][2:]))
        self.store = Store(config["store"])
        self.scopes = {keccak(text=name): name for name in config["scopes"]}
        self.from_block = config["from_block"]
        self.criteria_text = Path(config["criteria_file"]).read_text()
        # Pays transaction fees only. It cannot sign for a human, so it may be an ordinary low-value key.
        self.relayer = Account.from_key(Path(config["relayer_key_file"]).read_text().strip())
        self.history = History(Path(config["data_dir"]))
        self._lock = threading.Lock()
        self._sending = threading.Lock()
        self._opened: dict[tuple[bytes, str], Opened] = {}
        self._tickets: dict[str, tuple[float, str, tuple]] = {}

    # ------------------------------------------------------------ queue

    def queue(self, account: str) -> list[dict]:
        account, snap = self.account(account), self.snapshot()
        entries = []
        for event in self.registry.events("Proposed", self.from_block, snap.latest):
            args = event["args"]
            if args["scope"] not in self.scopes:
                continue
            item = self.registry.item(snap.latest, args["itemId"])
            if not self.registry.is_open(snap, item):
                continue
            entries.append({
                "id": to_hex(args["itemId"]), "scope": self.scopes[item["scope"]], "author": item["author"],
                "closesAt": item["closes_at"], "attempt": args["attempt"],
                "reviewsIn": item["required_reviews"], "reviewsNeeded": self._policy(snap, item)["required"],
                "tier": self._tier(snap, item, account),
                "acted": self.registry.read(snap.latest, "hasActed", args["itemId"], account),
            })
        return sorted(entries, key=lambda e: (e["acted"], e["closesAt"]))

    # ------------------------------------------------------------ opening

    def prepare_open(self, item_id: str, account: str) -> dict:
        account, snap = self.account(account), self.snapshot()
        raw_id, item = self._item(snap, item_id)
        may_stop = item["status"] == APPROVED and self.registry.is_mandatory(snap, item["scope"], account)
        if self._tier(snap, item, account) == "none" and not may_stop:
            raise ToolError("This account has no seat on this skill.")
        locations = self.store.find(item["scope"], item["content_hash"])
        if not locations:
            raise ToolError("The encrypted skill is not in the shared storage.")
        package = self.store.get(locations[0])
        request = KeyRequest(self.registry, self.service, package, "review", raw_id)
        packages = [self.store.get(location) for location in locations]
        return self._ticket("open", (raw_id, account, request, packages), request.message.for_wallet())

    def finish_open(self, ticket: str, signature: str) -> dict:
        raw_id, account, request, packages = self._redeem("open", ticket)
        raw_signature = self._signature(signature)
        self._require_signer(request.message.signer, raw_signature, account)
        try:
            key = request.fetch(raw_signature)
        except SkillRefused as error:
            raise ToolError(_REFUSALS.get(str(error), f"The key service refused: {error}.")) from error
        except ValueError as error:
            raise ToolError("The key service sent an unusable reply.") from error
        skill, problem = None, None
        for package in packages:  # Anyone may add a file with this label, so one bad copy proves nothing.
            try:
                skill = package.open(key)
                break
            except PackageError as error:
                problem = problem or error
        if skill is None:
            raise ToolError(_REFUSALS.get(str(problem), "The stored file is not a valid skill. Do not approve it."))

        snap = self.snapshot()
        item = self.registry.item(snap.latest, raw_id)
        comments = {}
        for reviewer, _, review in self._reviews(snap, raw_id):
            try:
                comments[reviewer] = self.store.get_comment(review[2]).open(raw_id, key, review[2])
            except PackageError:
                comments[reviewer] = None
        self.history.remember(skill.content_hash, skill.title, skill.body)
        with self._lock:
            self._opened[raw_id, account] = Opened(skill, comments, item["reviews_digest"])
        return self.view(to_hex(raw_id), account)

    # ------------------------------------------------------------ view

    def view(self, item_id: str, account: str) -> dict:
        account, snap = self.account(account), self.snapshot()
        raw_id, item = self._item(snap, item_id)
        opened = self._get_opened(raw_id, account)
        skill, policy = opened.skill, self._policy(snap, item)
        findings, similar = self._findings(snap, item, opened, policy)

        def shown(name: str, text: str) -> dict:
            return {"name": name, "segments": segments(text, [f for f in findings if f.field == name])}

        reviews = []
        for reviewer, tier, review in self._reviews(snap, raw_id):
            text = opened.comments.get(reviewer)
            reviews.append({
                "reviewer": reviewer, "tier": tier,
                "passed": [n for i, n in enumerate(policy["criteria"]) if review[0] >> i & 1],
                "failed": [n for i, n in enumerate(policy["criteria"]) if review[1] >> i & 1],
                "comment": None if text is None else segments(text, check("comment", text)),
            })
        dependencies = [
            {"hash": d, "approved": self.registry.is_approved(snap, item["scope"], bytes.fromhex(d[2:]))}
            for d in skill.dependencies]
        problems = self._approval_problems(snap, raw_id, item, account, opened, policy, findings)
        return {
            "id": to_hex(raw_id), "contentHash": to_hex(item["content_hash"]), "scope": self.scopes[item["scope"]],
            "status": STATUSES[item["status"]], "author": item["author"], "closesAt": item["closes_at"],
            "tier": self._tier(snap, item, account),
            "decidable": self._decision_problem(snap, raw_id, item, account),
            "humansApproved": item["human_approvals"], "humansNeeded": policy["mandatory"],
            "reviewsIn": item["required_reviews"], "reviewsNeeded": policy["required"],
            "title": shown("title", skill.title), "kind": shown("kind", skill.kind), "body": shown("body", skill.body),
            "requirements": [shown(f"requirement {i + 1}", text) for i, text in enumerate(skill.requirements)],
            "dependencies": dependencies, "reviews": reviews, "similar": similar,
            "findings": [{"id": f.id, "level": f.level, "kind": f.kind, "field": f.field, "title": f.title, "detail": f.detail} for f in findings],
            "blockers": problems,
        }

    # ------------------------------------------------------------ deciding

    def prepare_decision(self, item_id: str, account: str, approve: bool, acknowledged: list[str]) -> dict:
        account, snap = self.account(account), self.snapshot()
        raw_id, item = self._item(snap, item_id)
        opened = self._get_opened(raw_id, account)
        problem = self._decision_problem(snap, raw_id, item, account)
        if problem:
            raise ToolError(problem)
        if approve is True:
            policy = self._policy(snap, item)
            findings, _ = self._findings(snap, item, opened, policy)
            problems = self._approval_problems(snap, raw_id, item, account, opened, policy, findings)
            if problems:
                raise ToolError(problems[0])
            if {f.id for f in findings if f.level == "warn"} - set(acknowledged):
                raise ToolError("There is a warning you have not confirmed. Reload the skill and check the warnings again.")
        elif approve is not False:
            raise ToolError("Choose approve or reject.")
        fields = {"itemId": raw_id, "approve": approve, "reviewsDigest": item["reviews_digest"], "deadline": snap.timestamp + 900}
        return self.ask_wallet("decide", account, "Decide", fields, len(acknowledged))

    def finish_decision(self, ticket: str, signature: str) -> dict:
        account, fields, acknowledged, raw_signature = self.check_wallet("decide", ticket, signature)
        raw_id = fields["itemId"]
        self.send(self.registry.contract.functions.decide(
            raw_id, account, fields["approve"], fields["reviewsDigest"], fields["deadline"], raw_signature))
        opened = self._get_opened(raw_id, account)
        self.history.decided(raw_id, account, "approve" if fields["approve"] else "reject", time.time() - opened.at, acknowledged)
        return self.view(to_hex(raw_id), account)

    # ------------------------------------------------------------ signing for the contract

    def ask_wallet(self, kind: str, account: str, name: str, fields: dict, state: object) -> dict:
        """Prepare a message for the contract. `state` comes back with the signature."""
        domain = {
            "name": "KnowledgeRegistry", "version": "1", "chainId": self.registry.chain_id(),
            "verifyingContract": self.registry.address,
        }
        return self._ticket(kind, (account, name, fields, domain, state), typed_data(domain, name, CONTRACT_TYPES[name], fields))

    def check_wallet(self, kind: str, ticket: str, signature: str) -> tuple[str, dict, object, bytes]:
        """Make sure that the right account signed exactly what was prepared."""
        account, name, fields, domain, state = self._redeem(kind, ticket)
        raw_signature = self._signature(signature)
        message = encode_typed_data(domain, {name: [{"name": n, "type": t} for n, t in CONTRACT_TYPES[name]]}, fields)
        self._require_signer(lambda s: Account.recover_message(message, signature=s), raw_signature, account)
        return account, fields, state, raw_signature

    def send(self, function) -> None:
        w3 = self.registry.w3
        try:
            with self._sending:
                transaction = function.build_transaction({
                    "from": self.relayer.address, "nonce": w3.eth.get_transaction_count(self.relayer.address, "pending")})
                sent = w3.eth.send_raw_transaction(self.relayer.sign_transaction(transaction).raw_transaction)
            receipt = w3.eth.wait_for_transaction_receipt(sent, timeout=120)
        except Exception as error:
            raise ToolError("What you signed may not have been recorded. Reload the skill to check before you sign again.") from error
        if receipt["status"] != 1:
            raise ToolError("The contract refused what you signed. Reload the skill to see its current state.")

    # ------------------------------------------------------------ rules

    def _findings(self, snap, item: dict, opened: Opened, policy: dict) -> tuple[list[Finding], list[dict]]:
        skill = opened.skill
        fields = [("title", skill.title), ("kind", skill.kind), ("body", skill.body)]
        fields += [(f"requirement {i + 1}", text) for i, text in enumerate(skill.requirements)]
        if sum(len(text) for _, text in fields) > MAX_TEXT:
            # Checks and people both fail on very long texts.
            return [Finding("block", "length", "body", "Too long to review", f"The limit is {MAX_TEXT:,} characters.")], []
        findings = [f for name, text in fields for f in check(name, text)]
        if not policy["criteria_match"]:
            findings.append(Finding("warn", "criteria", "", "Quality criteria do not match",
                                    "Your criteria file is not the one this policy names, so the criteria are only numbered."))
        for dependency in skill.dependencies:
            if not self.registry.is_approved(snap, item["scope"], bytes.fromhex(dependency[2:])):
                findings.append(Finding("warn", "dependency", "", "Depends on a skill that is not approved",
                                        f"Agents cannot load this skill until {dependency[:10]}… is approved.", evidence=dependency))
        for reviewer, text in sorted(opened.comments.items()):
            if text is None:
                findings.append(Finding("warn", "evidence", "", "Written evidence is missing",
                                        f"The comment of reviewer {reviewer[:8]}… cannot be found or does not match its signed hash.",
                                        evidence=reviewer))
        parent = item["parent_hash"]
        if parent != bytes(32) and self._withdrawn(snap, parent):
            findings.append(Finding("warn", "parent", "", "Based on a rejected or revoked skill",
                                    "The author declares that this is a new version of it.", evidence=parent.hex()))
        similar = []
        for content_hash, title, body in self.history.others(item["content_hash"]):
            score = similarity(body, skill.body)
            if score < SIMILAR:
                continue
            state = self._withdrawn(snap, content_hash)
            if not state:
                live = self.registry.is_approved(snap, item["scope"], content_hash)
                state = "approved" if live else "not approved"
            similar.append({"hash": to_hex(content_hash), "title": title, "score": score, "state": state, "body": body})
        similar.sort(key=lambda s: (s["state"] not in ("rejected", "revoked"), -s["score"]))
        for match in similar:
            if match["state"] in ("rejected", "revoked"):
                findings.append(Finding("warn", "similar", "", f"Similar to a {match['state']} skill",
                                        f"{match['score']:.0%} similar. Compare the two below.", evidence=match["hash"]))
        shown = []
        for match in similar[:5]:
            changes = diff(match.pop("body"), skill.body)
            shown.append({
                **match, "score": round(match["score"], 2), "title": segments(match["title"]),
                "changes": changes and [{"op": c["op"], "segments": segments(c["text"])} for c in changes]})
        findings.sort(key=lambda f: f.level != "block")
        return findings, shown

    def _decision_problem(self, snap, raw_id: bytes, item: dict, account: str) -> str | None:
        """Why this person cannot decide at all, or None."""
        if self._tier(snap, item, account) != "mandatory":
            return "Only a mandatory human can decide. You can read this skill."
        if item["status"] != PENDING:
            return f"This skill is already {STATUSES[item['status']]}."
        if self.registry.read(snap.latest, "hasActed", raw_id, account):
            return "You have already decided on this skill."
        if not self.registry.is_open(snap, item):
            return "This skill can no longer be decided."
        return None

    def _approval_problems(self, snap, raw_id, item, account, opened, policy, findings) -> list[str]:
        """Why approval is not possible yet. Rejection does not depend on these."""
        problems = []
        if item["reviews_digest"] != opened.digest:
            problems.append("A new review arrived. Reload the skill to read it.")
        missing = policy["required"] - item["required_reviews"]
        if missing > 0:
            problems.append(f"{missing} required review{'s are' if missing != 1 else ' is'} still missing.")
        problems += [f"{f.title}." for f in findings if f.level == "block"]
        return problems

    def _withdrawn(self, snap, content_hash: bytes) -> str | None:
        if self.registry.read(snap.latest, "isRevoked", content_hash):
            return "revoked"
        return "rejected" if self.registry.read(snap.latest, "isRejected", content_hash) else None

    # ------------------------------------------------------------ helpers

    def snapshot(self):
        return self.registry.snapshot()

    @staticmethod
    def account(account: str) -> str:
        if not isinstance(account, str) or not Web3.is_address(account):
            raise ToolError("Connect your wallet first.")
        return Web3.to_checksum_address(account)

    def _item(self, snap, item_id: str) -> tuple[bytes, dict]:
        try:
            raw_id = bytes.fromhex(item_id.removeprefix("0x"))
        except (ValueError, AttributeError):
            raw_id = b""
        item = self.registry.item(snap.latest, raw_id) if len(raw_id) == 32 else {"status": 0}
        if item["status"] == 0 or item["scope"] not in self.scopes:
            raise ToolError("This skill is not known to the contract.")
        return raw_id, item

    def _tier(self, snap, item: dict, account: str) -> str:
        return TIERS[self.registry.read(snap.latest, "tierOf", item["policy_id"], account)]

    def _policy(self, snap, item: dict) -> dict:
        mandatory, required, _, config = self.registry.read(snap.latest, "getPolicy", item["policy_id"])
        match = keccak(text=self.criteria_text) == config[5]
        names = self.criteria_text.splitlines()
        if not match or len(names) != config[2]:
            match, names = False, [f"Criterion {i}" for i in range(config[2])]
        return {"mandatory": mandatory, "required": required, "criteria": names, "criteria_match": match}

    def _reviews(self, snap, raw_id: bytes) -> list[tuple[str, str, tuple]]:
        events = self.registry.events("Reviewed", self.from_block, snap.latest, itemId=raw_id)
        found = []
        for event in events:
            reviewer = event["args"]["reviewer"]
            found.append((reviewer, TIERS[event["args"]["tier"]], self.registry.read(snap.latest, "getReview", raw_id, reviewer)))
        return found

    def is_open(self, raw_id: bytes, account: str) -> bool:
        with self._lock:
            return (raw_id, account) in self._opened

    def _get_opened(self, raw_id: bytes, account: str) -> Opened:
        with self._lock:
            opened = self._opened.get((raw_id, account))
        if opened is None:
            raise ToolError("Open the skill first.")
        return opened

    @staticmethod
    def _signature(signature: str) -> bytes:
        try:
            raw = bytes.fromhex(signature.removeprefix("0x"))
        except (ValueError, AttributeError) as error:
            raise ToolError("The wallet did not return a signature.") from error
        if len(raw) != 65:
            raise ToolError("The wallet did not sign with an ordinary key. The contract accepts only those from humans.")
        return raw

    @staticmethod
    def _require_signer(recover, signature: bytes, account: str) -> None:
        try:
            signer = recover(signature)
        except Exception as error:
            raise ToolError("The wallet returned an invalid signature.") from error
        if signer != account:
            raise ToolError("Another account signed. Select the right account in your wallet and try again.")

    def _ticket(self, kind: str, state: tuple, data: dict) -> dict:
        ticket, now = secrets.token_urlsafe(24), time.time()
        with self._lock:
            self._tickets = {k: v for k, v in self._tickets.items() if now - v[0] < TICKET_SECONDS}
            self._tickets[ticket] = (now, kind, state)
        return {"ticket": ticket, "typedData": json.dumps(data)}

    def _redeem(self, kind: str, ticket: str) -> tuple:
        """Each ticket works once, so what was prepared is exactly what is sent."""
        with self._lock:
            created, stored, state = self._tickets.pop(ticket, (0.0, "", ())) if isinstance(ticket, str) else (0.0, "", ())
        if stored != kind or time.time() - created > TICKET_SECONDS:
            raise ToolError("This took too long. Try again.")
        return state


__all__ = ["ChainUnavailable", "ReviewTool", "ToolError"]

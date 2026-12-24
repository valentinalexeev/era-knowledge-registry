"""Stopping an approved skill: suspend it, revoke it for good, or lift a suspension.

Stopping is always possible without reading the skill first, because speed matters. Lifting is like approving:
the tool asks for it only after this person has opened the text.
"""

from __future__ import annotations

from eth_utils import keccak

from .checks import Finding, segments
from .core import ReviewTool, ToolError, to_hex

ACTIONS = {"suspend": ("Suspend", "suspend"), "revoke": ("Revoke", "revoke"), "lift": ("Lift", "liftSuspension")}
_EVENTS = ("Approved", "SuspendVoted", "RevokeVoted", "Suspended", "SuspensionLifted", "PolicySet")
_ORDER = ("suspended", "in use", "expired", "withdrawn", "revoked")


class Withdrawals:
    def __init__(self, tool: ReviewTool) -> None:
        self.tool, self.registry = tool, tool.registry

    # ------------------------------------------------------------ list and view

    def skills(self, account: str) -> list[dict]:
        """Every skill that was ever approved in this person's scopes, with its current state."""
        self.tool.account(account)
        snap = self.tool.snapshot()
        events, found = self._events(snap), []
        for scope, content_hash in {(e["args"]["scope"], e["args"]["contentHash"]) for e in events if e["event"] == "Approved"}:
            state, valid_until = self._state(snap, scope, content_hash)
            found.append({
                "scope": self.tool.scopes[scope], "contentHash": to_hex(content_hash), "state": state, "validUntil": valid_until,
                "title": self._title(content_hash), "revokeVotes": len(self._revokers(events, scope, content_hash)),
            })
        return sorted(found, key=lambda s: (_ORDER.index(s["state"]), s["contentHash"]))

    def view(self, scope: str, content_hash: str, account: str) -> dict:
        account, snap = self.tool.account(account), self.tool.snapshot()
        raw_scope, raw_hash, item_id = self._find(snap, scope, content_hash)
        events = self._events(snap)
        state, valid_until = self._state(snap, raw_scope, raw_hash)
        actions, problem = self._actions(snap, events, raw_scope, raw_hash, account, item_id)
        steps = {
            "Approved": "Approved", "SuspendVoted": "Voted to suspend", "RevokeVoted": "Signed to revoke",
            "Suspended": "Suspended", "SuspensionLifted": "Suspension lifted"}
        return {
            "scope": scope, "contentHash": content_hash, "state": state, "validUntil": valid_until, "item": to_hex(item_id),
            "title": self._title(raw_hash),
            "opened": self.tool.view(to_hex(item_id), account) if self.tool.is_open(item_id, account) else None,
            "history": [{"what": steps[e["event"]], "by": e["args"].get("by")} for e in events
                        if e["event"] in steps and (e["args"]["scope"], e["args"]["contentHash"]) == (raw_scope, raw_hash)],
            "problem": problem,
            "actions": [{"action": name, "effect": effect, "needsReading": needs_reading,
                         "findings": [{"id": f.id, "title": f.title, "detail": f.detail} for f in findings]}
                        for name, (effect, findings, needs_reading) in actions.items()],
        }

    # ------------------------------------------------------------ signing

    def prepare(self, scope: str, content_hash: str, account: str, action: str, acknowledged: list[str]) -> dict:
        account, snap = self.tool.account(account), self.tool.snapshot()
        raw_scope, raw_hash, item_id = self._find(snap, scope, content_hash)
        actions, problem = self._actions(snap, self._events(snap), raw_scope, raw_hash, account, item_id)
        if problem:
            raise ToolError(problem)
        if not isinstance(action, str) or action not in actions:
            raise ToolError("This is not possible in the skill's current state. Reload it.")
        _, findings, needs_reading = actions[action]
        if needs_reading:
            raise ToolError("Open the skill and read it before you lift the suspension.")
        if {f.id for f in findings} - set(acknowledged):
            raise ToolError("There is a warning you have not confirmed. Reload the skill and check the warnings again.")
        fields = {
            "scope": raw_scope, "contentHash": raw_hash, "policyId": self.registry.read(snap.latest, "currentPolicy", raw_scope),
            "round": self.registry.read(snap.latest, "suspensionRound", raw_scope, raw_hash), "deadline": snap.timestamp + 900}
        state = (scope, content_hash, action, len(acknowledged))
        return self.tool.ask_wallet("withdraw", account, ACTIONS[action][0], fields, state)

    def finish(self, ticket: str, signature: str) -> dict:
        account, fields, (scope, content_hash, action, acknowledged), raw_signature = self.tool.check_wallet("withdraw", ticket, signature)
        self.tool.send(getattr(self.registry.contract.functions, ACTIONS[action][1])(
            fields["scope"], fields["contentHash"], account, fields["deadline"], raw_signature))
        self.tool.history.decided(fields["contentHash"], account, action, 0, acknowledged)
        return self.view(scope, content_hash, account)

    # ------------------------------------------------------------ rules

    def _actions(self, snap, events, scope: bytes, content_hash: bytes, account: str, item_id: bytes) -> tuple[dict, str | None]:
        """What this person can sign now: the effect, what they must confirm, and whether they must read the skill first."""
        policy_id = self.registry.read(snap.latest, "currentPolicy", scope)
        if not self.registry.is_mandatory(snap, scope, account):
            return {}, "Only a mandatory human of the current policy can stop or resume a skill."
        state, _ = self._state(snap, scope, content_hash)
        if state == "revoked":
            return {}, "This skill is revoked for good. This cannot be undone."
        actions, voters = {}, self._revokers(events, scope, content_hash)
        if state == "in use":
            actions["suspend"] = "Agents stop getting this skill at once in this scope. A mandatory human can lift this later.", [], False
        if state == "suspended":
            findings = [Finding("warn", "vote", "", "Someone signed to revoke this skill",
                                f"{voter[:8]}… signed. Lifting the suspension cancels that signature.", evidence=voter) for voter in voters]
            effect = "Agents can get this skill again, while its approval lasts. Votes to suspend or revoke are cleared."
            actions["lift"] = effect, findings, not self.tool.is_open(item_id, account)
        if account not in voters:
            alone = self.registry.read(snap.latest, "getPolicy", policy_id)[0] == 1
            if voters or alone:
                final = Finding("warn", "final", "", "This cannot be undone",
                                "Your signature revokes this content for good, in every scope. A new copy of the text would need a new review and approval.",
                                evidence=str(len(voters)))
                actions["revoke"] = "Yours is the last signature needed.", [final], False
            else:
                stops = "The skill stays suspended" if state == "suspended" else "Agents stop getting this skill at once"
                effect = f"{stops} in this scope. When a second mandatory human signs, it is revoked for good, in every scope."
                actions["revoke"] = effect, [], False
        return actions, None

    def _state(self, snap, scope: bytes, content_hash: bytes) -> tuple[str, int]:
        read = self.registry.read
        valid_until, policy_id = read(snap.latest, "approvals", scope, content_hash)
        if read(snap.latest, "isRevoked", content_hash):
            state = "revoked"
        elif read(snap.latest, "isSuspended", scope, content_hash):
            state = "suspended"
        elif read(snap.latest, "getPolicy", policy_id)[2]:
            state = "withdrawn"  # The owner no longer trusts the policy that approved it.
        else:
            state = "in use" if valid_until > snap.timestamp else "expired"
        return state, valid_until

    def _title(self, content_hash: bytes) -> list[dict] | None:
        """Known only for skills that were opened on this computer."""
        title = self.tool.history.title(content_hash)
        return None if title is None else segments(title)

    def _events(self, snap) -> list:
        found = [e for name in _EVENTS for e in self.registry.events(name, self.tool.from_block, snap.latest) if e["args"]["scope"] in self.tool.scopes]
        return sorted(found, key=lambda e: (e["blockNumber"], e["logIndex"]))

    @staticmethod
    def _revokers(events, scope: bytes, content_hash: bytes) -> list[str]:
        """Whose signatures count now. A lifted suspension and a new policy both start the count again."""
        voters = []
        for event in events:
            args = event["args"]
            if args["scope"] != scope or args.get("contentHash", content_hash) != content_hash:
                continue
            if event["event"] in ("PolicySet", "SuspensionLifted"):
                voters = []
            elif event["event"] == "RevokeVoted":
                voters.append(args["by"])
        return voters

    def _find(self, snap, scope: str, content_hash: str) -> tuple[bytes, bytes, bytes]:
        """The scope, the hash and the latest item under which the content was approved."""
        try:
            raw_scope, raw_hash = keccak(text=scope), bytes.fromhex(content_hash.removeprefix("0x"))
        except (TypeError, ValueError, AttributeError):
            raw_scope = raw_hash = b""
        if raw_scope in self.tool.scopes and len(raw_hash) == 32:
            approved = self.registry.events("Approved", self.tool.from_block, snap.latest, scope=raw_scope, contentHash=raw_hash)
            if approved:
                return raw_scope, raw_hash, approved[-1]["args"]["itemId"]
        raise ToolError("This skill was never approved in your scopes.")

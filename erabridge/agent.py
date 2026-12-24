"""What an agent uses in place of ERA's own client. ERA says which skills fit; the loader supplies their text.

    python -m erabridge.agent config.json < request.json

Nothing that ERA writes reaches the model: not its bodies, its advice or its questions. So this holds in all three
ERA modes, and also when ERA, its database or the gate is wrong or taken over.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from eth_utils import keccak

from keygate.chain import Registry
from keygate.client import ServiceAddress, SkillLoader, SkillRefused
from keygate.package import PackageError, Store

from .gate import ITEM_ID, source_line

MAX_BYTES = 1 << 20
MAX_SKILLS = 50
_READS = {"query", "answer_clarification", "retry_encoding", "clarify_address"}
_CARDS = ("artifacts", "advisories", "materials")
# Fields an agent needs to go on with a task. Values must look like identifiers, never like sentences.
_PLAIN = {
    "state", "phase", "task_id", "agent_id", "task_key", "context_id", "session_id", "namespace", "borrow_id", "plan_id",
    "plan_sha256", "clarification_id", "delivery_decision", "memory_mode", "practice_protocol", "report_accepted",
    "fallback", "complete_for_known_graph", "revoked", "error", "operation", "status", "reason", "code", "field", "query_id",
    "request_id", "parent_query_id", "operation_id", "event_id", "project_id", "response_sha256", "context_revision",
    "environment_revision", "deadline", "deadline_unix", "valid_until", "current", "outcome", "busy", "next_action", "command",
    "publication", "publication_mode", "outcome_verification", "decision", "authorizes_action", "automatic_retry", "ref", "characters",
}
_NESTED = {
    "experience_request", "observation_scope", "receipt", "task", "tasks", "operations", "availability", "publication_receipt",
    "task_result", "evidence", "encoding_recovery", "slice",
}
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,160}")


class EraClient:
    """ERA's network protocol: one JSON request over HTTPS with a client certificate."""

    def __init__(self, profile: str | Path) -> None:
        path = Path(profile).resolve()
        self.profile = json.loads(path.read_text())
        url = urlsplit(self.profile["endpoint"])
        if url.scheme != "https" or not url.hostname:
            raise ValueError("ERA must be reached over https")
        self._address = url.hostname, url.port or 443
        # The same settings as ERA's own client: this checks the certificate chain and the host name.
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self._tls.load_verify_locations(path.parent / self.profile["ca"])
        self._tls.load_cert_chain(path.parent / self.profile["cert"], path.parent / self.profile["key"])

    def __call__(self, request: dict) -> dict:
        connection = http.client.HTTPSConnection(*self._address, context=self._tls, timeout=600)
        try:
            body = json.dumps({**request, "namespace": self.profile["namespace"]}).encode()
            connection.request("POST", "/v1/memory", body, {"Content-Type": "application/json"})
            raw = connection.getresponse().read(MAX_BYTES + 1)
        finally:
            connection.close()
        reply = json.loads(raw) if len(raw) <= MAX_BYTES else None
        if not isinstance(reply, dict):
            raise ValueError("ERA sent an unusable reply")
        return reply


def _plain(reply: dict, depth: int = 3) -> dict:
    def safe(value) -> bool:
        return isinstance(value, (bool, int, float)) or (isinstance(value, str) and _TOKEN.fullmatch(value) is not None)

    found = {key: value for key, value in reply.items() if key in _PLAIN and safe(value)}
    for key in _NESTED & reply.keys() if depth else ():
        value = reply[key]
        if isinstance(value, dict):
            found[key] = _plain(value, depth - 1)
        elif isinstance(value, list):
            found[key] = [_plain(entry, depth - 1) for entry in value[:MAX_SKILLS] if isinstance(entry, dict)]
    return found


def _references(cards: object) -> list[tuple[str, int]]:
    found = []
    for card in cards if isinstance(cards, list) else []:
        artifact, version = (card.get("id"), card.get("version")) if isinstance(card, dict) else (None, None)
        if isinstance(artifact, str) and ITEM_ID.fullmatch(artifact) and type(version) is int and version > 0:
            if (artifact, version) not in found:
                found.append((artifact, version))
    return found[:MAX_SKILLS]


class GuardedEra:
    def __init__(self, era: Callable[[dict], dict], loader: SkillLoader, namespace: str) -> None:
        self._era, self._loader, self._namespace = era, loader, namespace

    def request(self, request: dict) -> dict:
        """Send any ERA request and return a reply that is safe to show to a model."""
        return self.clean(self._era(request), read=request.get("action") in _READS)

    def clean(self, reply: dict, read: bool) -> dict:
        """Take ERA's reply apart: keep identifiers, and put approved text in place of ERA's."""
        safe = _plain(reply)
        # ERA's desktop command puts the selection one level down.
        selection = reply["slice"] if isinstance(reply.get("slice"), dict) else reply
        if "admitted" in reply:
            safe["admitted"] = [{"id": a, "version": v} for a, v in _references(reply["admitted"])]
        if selection.get("state") == "clarification_required" or selection.get("clarification") or selection.get("clarifications"):
            safe["withheld"] = "ERA asked a question. Nobody approved its text, so it is not shown. You can answer 'unknown'."
        if read:
            safe.update(skills=[], refused=[])
            cards = [c for name in _CARDS if isinstance(selection.get(name), list) for c in selection[name]]
            for artifact, version in _references(cards):
                try:
                    safe["skills"].append(self._load(artifact, version))
                except SkillRefused as error:
                    safe["refused"].append({"id": artifact, "version": version, "reason": str(error)})
            # An incomplete set can be unsafe to follow, so say so plainly.
            safe["complete_for_known_graph"] = selection.get("complete_for_known_graph") is True and not safe["refused"]
        return safe

    def _load(self, artifact: str, version: int) -> dict:
        source = source_line(self._namespace, artifact, version)
        try:
            location = self._loader.store.get_pointer(source)
        except PackageError as error:
            raise SkillRefused(str(error)) from error
        skill = self._loader.load(location)
        # The pointer is not trusted: it could name another approved skill.
        if source not in skill.requirements:
            raise SkillRefused("not_the_item_era_named")
        return {
            "id": artifact, "version": version, "kind": skill.kind, "title": skill.title, "body": skill.body,
            "requirements": list(skill.requirements),
        }


def make_loader(config: dict) -> SkillLoader:
    registry = Registry(
        config["rpc"], config["registry"], confirmations=config["confirmations"], max_block_age=config["max_block_age"])
    service = ServiceAddress(config["service_url"], bytes.fromhex(config["service_public_key"][2:]))
    key = bytes.fromhex(Path(config["agent_key_file"]).read_text().strip())
    return SkillLoader(key, registry, service, Store(config["store"]), keccak(text=config["scope"]))


def connect(config: dict) -> GuardedEra:
    era = EraClient(config["era_profile"])
    return GuardedEra(era, make_loader(config), era.profile["namespace"])


def main() -> None:
    print(json.dumps(connect(json.loads(Path(sys.argv[1]).read_text())).request(json.load(sys.stdin)), ensure_ascii=False))


if __name__ == "__main__":
    main()

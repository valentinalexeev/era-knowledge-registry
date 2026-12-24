"""The gate process: takes what ERA admitted, proposes it on the contract, and releases what humans approved.

    python -m erabridge.gate config.json                 run until stopped
    python -m erabridge.gate config.json install ROLE    once, with a database administrator in PGUSER etc.
    python -m erabridge.gate config.json resubmit ID     propose an item again, for example to renew it
    python -m erabridge.gate config.json submit-file F   propose the items of an imported memory file, or renew them

ERA has already read an item when it arrives here. The gate decides who else may.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import psycopg
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak
from psycopg import sql
from psycopg.rows import dict_row

from keygate.chain import PENDING, ChainUnavailable, Registry
from keygate.client import Author, ServiceAddress, SkillRefused
from keygate.package import Skill, Store
from keygate.protocol import CONTRACT_TYPES

KINDS = {"знание": "knowledge", "skill": "skill", "tool": "tool"}
ITEM_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


def source_line(namespace: str, artifact: str, version: int) -> str:
    """Ties a skill to one ERA item. It is part of the approved text, so agents can rely on it."""
    return f"Source: ERA {namespace} {artifact} version {version}"


def imported(namespace: str) -> str:
    """Items of an imported memory file get their own name, so they cannot be taken for items in ERA's database."""
    return namespace + "/imported"


def install(admin: psycopg.Connection, era_schema: str, gate_role: str) -> None:
    script = sql.SQL((Path(__file__).parent / "gate.sql").read_text())
    with admin.transaction():
        admin.execute(script.format(gate=sql.Identifier(gate_role), era=sql.Identifier(era_schema)))


def _explain(problem: Exception) -> str:
    names = {"0x" + keccak(text=f"{n}()")[:4].hex(): n for n in (
        "AlreadyApproved", "AlreadyRejected", "AlreadyRevoked", "AlreadyProposed", "AuthorBlocksPolicy", "NotAuthor",
        "StalePolicy", "TooManyPending")}
    found = next((name for code, name in names.items() if code in str(problem)), None)
    return f"the contract answered {found}" if found else f"{type(problem).__name__}: {problem}"[:500]


def _card_item(card: dict) -> dict:
    """One card of an imported memory file, in the form of a database row."""
    beacon = dict(card.get("beacon") or json.loads(card.get("beacon_json") or "{}"))
    beacon["dependencies"] = [*beacon.get("dependencies", []), *card.get("dependencies", [])]
    item = {
        "id": card["id"], "version": card["version"], "kind": card.get("kind", "skill"), "title": card["title"], "body": card["body"],
        "preconditions": card.get("preconditions") or "", "class_key": card.get("class_key", "unknown"), "env": card.get("env", "unknown"),
        "pre_json": json.dumps(card["query_contract"]["conditions"], ensure_ascii=False, sort_keys=True),
        "beacon_json": json.dumps(beacon, ensure_ascii=False, sort_keys=True), "author_id": card.get("author_id", "unknown"),
        "supersedes": None,
    }
    return {**item, "fingerprint": keccak(text=json.dumps(item, sort_keys=True)).hex()}


class Gate:
    def __init__(self, config: dict) -> None:
        self._config = config
        self.schema, self.namespace = config["era_schema"], config["era_namespace"]
        self.scope = keccak(text=config["scope"])
        self.registry = Registry(
            config["rpc"], config["registry"], confirmations=config["confirmations"], max_block_age=config["max_block_age"])
        self.store = Store(config["store"])
        self._key = bytes.fromhex(Path(config["author_key_file"]).read_text().strip())
        self.relayer = Account.from_key(Path(config["relayer_key_file"]).read_text().strip())
        service = ServiceAddress(config["service_url"], bytes.fromhex(config["service_public_key"][2:]))
        self.author = Author(self._key, self.registry, service, self.store, self.scope)
        self.db = psycopg.connect(config["database"], autocommit=True, row_factory=dict_row)
        self.max_outage = config["max_outage"]

    def _run(self, query: str, *args) -> list[dict]:
        cursor = self.db.execute(sql.SQL(query).format(era=sql.Identifier(self.schema)), args)
        return cursor.fetchall() if cursor.description else []

    # ------------------------------------------------------------ one round

    def sync(self) -> None:
        self._require_trigger()
        snap = self.registry.snapshot()
        items = self._run(
            "SELECT *, approval_gate.fingerprint(to_jsonb(a)) AS fingerprint FROM {era}.artifacts a "
            "WHERE retired = 0 AND NOT approval_gate.never_served(status) ORDER BY created_at, id")
        released = {r["artifact"]: r for r in self._run("SELECT * FROM approval_gate.releases WHERE era_schema = %s", self.schema)}
        # Withdraw first, so that trouble with new items cannot delay it.
        for artifact, release in list(released.items()):
            if not self.registry.is_approved(snap, self.scope, release["content_hash"]):
                self._withdraw(artifact)
                del released[artifact]
        for item in items:
            if item["id"] in released and released[item["id"]]["fingerprint"] == item["fingerprint"]:
                continue
            submission = self._submission(item)
            if submission is None:
                try:
                    submission = self._submit(item)
                except SkillRefused as error:
                    print(f"{item['id']}: not submitted: {error}", file=sys.stderr, flush=True)
                    continue
            if self.registry.is_approved(snap, self.scope, submission["content_hash"]):
                self._release(item, submission)
            elif not submission["proposed"]:
                self._propose(item, submission)

    def _submission(self, item: dict) -> dict | None:
        found = self._run(
            "SELECT * FROM approval_gate.submissions WHERE era_schema = %s AND artifact = %s AND fingerprint = %s",
            self.schema, item["id"], item["fingerprint"])
        return found[0] if found else None

    def _latest_hash(self, artifact: str, version: int | None = None) -> bytes | None:
        """The newest submitted content of an ERA item, optionally of one version."""
        found = self._run(
            "SELECT s.content_hash FROM approval_gate.submissions s WHERE s.era_schema = %s AND s.artifact = %s "
            "AND (%s::int IS NULL OR s.version = %s) ORDER BY s.version DESC, s.ctid DESC LIMIT 1",
            self.schema, artifact, version, version)
        return bytes(found[0]["content_hash"]) if found else None

    def _submit(self, item: dict) -> dict:
        """Encrypt one item, deposit its key and remember where it is."""
        skill = self._skill(item)
        location = self.author.publish(skill)
        self._run(
            "INSERT INTO approval_gate.submissions(era_schema, artifact, version, fingerprint, content_hash, location) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            self.schema, item["id"], item["version"], item["fingerprint"], skill.content_hash, location)
        return {"content_hash": skill.content_hash, "location": location, "proposed": False}

    def _skill(self, item: dict) -> Skill:
        """Everything that ERA would use goes into the text that reviewers and humans read."""
        if not ITEM_ID.fullmatch(item["id"]):
            raise SkillRefused("bad_item_id")
        beacon = json.loads(item["beacon_json"])
        dependencies = []
        for dependency in beacon.get("dependencies", []):
            content_hash = self._latest_hash(dependency["artifact_id"], dependency["version"])
            if content_hash is None:
                raise SkillRefused("waiting_for_dependency")
            dependencies.append("0x" + content_hash.hex())
        requirements = [f"Applies when: {item['preconditions']}"] if item["preconditions"].strip() else []
        requirements += [f"ERA class: {item['class_key']}", f"ERA environment: {item['env']}"]
        if json.loads(item["pre_json"]):
            requirements.append(f"ERA conditions: {item['pre_json']}")
        if beacon:
            requirements.append(f"ERA address: {item['beacon_json']}")
        requirements += [f"Written by: {item['author_id']}", source_line(self.namespace, item["id"], item["version"])]
        return Skill.create(KINDS[item["kind"]], item["title"], item["body"], requirements, dependencies)

    def _propose(self, item: dict, submission: dict) -> None:
        content_hash = bytes(submission["content_hash"])
        parent = (self._latest_hash(item["supersedes"]) if item["supersedes"] else None) or bytes(32)
        f, error = self.registry.contract.functions, None
        try:
            policy, attempt = f.currentPolicy(self.scope).call(), f.nextAttempt(self.scope, content_hash).call()
            item_id = f.itemId(self.scope, content_hash, policy, attempt).call()
            if f.getItem(item_id).call()[6] != PENDING:  # Otherwise it was sent before a restart.
                fields = {
                    "scope": self.scope, "contentHash": content_hash, "parentHash": parent, "policyId": policy,
                    "attempt": attempt, "deadline": self.registry.snapshot().timestamp + 900,
                }
                domain = {
                    "name": "KnowledgeRegistry", "version": "1", "chainId": self.registry.chain_id(),
                    "verifyingContract": self.registry.address,
                }
                types = {"Propose": [{"name": n, "type": t} for n, t in CONTRACT_TYPES["Propose"]]}
                signature = Account.sign_message(encode_typed_data(domain, types, fields), self._key).signature
                self._send(f.propose(self.scope, content_hash, parent, self.author.address, fields["deadline"], signature))
        except ChainUnavailable:
            raise
        except Exception as problem:  # A full queue or a missing policy: try again in the next round.
            error = _explain(problem)
        self._run(
            "UPDATE approval_gate.submissions SET proposed = %s, error = %s WHERE era_schema = %s AND content_hash = %s",
            error is None, error, self.schema, content_hash)

    def _send(self, function) -> None:
        w3 = self.registry.w3
        nonce = w3.eth.get_transaction_count(self.relayer.address, "pending")
        signed = self.relayer.sign_transaction(function.build_transaction({"from": self.relayer.address, "nonce": nonce}))
        receipt = w3.eth.wait_for_transaction_receipt(w3.eth.send_raw_transaction(signed.raw_transaction), timeout=120)
        if receipt["status"] != 1:
            raise RuntimeError("transaction failed")

    # ------------------------------------------------------------ release and withdraw

    def _release(self, item: dict, submission: dict) -> None:
        self.store.put_pointer(source_line(self.namespace, item["id"], item["version"]), submission["location"])
        with self.db.transaction():
            self._run(
                "INSERT INTO approval_gate.releases VALUES (%s, %s, %s, %s) ON CONFLICT (era_schema, artifact) "
                "DO UPDATE SET fingerprint = excluded.fingerprint, content_hash = excluded.content_hash",
                self.schema, item["id"], item["fingerprint"], submission["content_hash"])
            self._touch(item["id"])

    def _withdraw(self, artifact: str) -> None:
        with self.db.transaction():
            self._run("DELETE FROM approval_gate.releases WHERE era_schema = %s AND artifact = %s", self.schema, artifact)
            self._touch(artifact)

    def _touch(self, artifact: str) -> None:
        """Let the trigger decide again."""
        self._run("UPDATE {era}.artifacts SET valid_from = valid_from WHERE id = %s", artifact)

    def withdraw_all(self) -> None:
        for release in self._run("SELECT artifact FROM approval_gate.releases WHERE era_schema = %s", self.schema):
            self._withdraw(release["artifact"])

    def resubmit(self, artifact: str) -> str | None:
        """Propose an item again. Returns why it was refused, or None."""
        self._run("UPDATE approval_gate.submissions SET proposed = false WHERE era_schema = %s AND artifact = %s", self.schema, artifact)
        for item in self._run("SELECT *, approval_gate.fingerprint(to_jsonb(a)) AS fingerprint FROM {era}.artifacts a WHERE id = %s", artifact):
            if submission := self._submission(item):
                self._propose(item, submission)
                return self._submission(item)["error"]
        return "The gate has not submitted this item yet."

    def submit_file(self, path: str) -> dict[str, str]:
        """ERA's MCP profile reads such a file and not the database, so the hold does not cover it. Safe to repeat."""
        document = json.loads(Path(path).read_text("utf-8-sig"))
        files = Gate({**self._config, "era_schema": "file:" + document["namespace"], "era_namespace": imported(document["namespace"])})
        return files._submit_cards([_card_item(card) for card in document["cards"]])

    def _submit_cards(self, waiting: list[dict]) -> dict[str, str]:
        outcome, snap = {}, self.registry.snapshot()
        while waiting:
            again = []
            for item in waiting:
                try:
                    submission = self._submission(item) or self._submit(item)
                except SkillRefused as error:
                    outcome[item["id"]] = f"not submitted: {error}"
                    again.append(item)
                    continue
                source = source_line(self.namespace, item["id"], item["version"])
                if self.registry.is_approved(snap, self.scope, submission["content_hash"]) or not self.store.has_pointer(source):
                    self.store.put_pointer(source, submission["location"])
                self._propose(item, submission)
                outcome[item["id"]] = self._submission(item)["error"] or "proposed"
            if len(again) == len(waiting):
                break
            waiting = again  # Some of them waited for a dependency.
        return outcome

    def _require_trigger(self) -> None:
        found = self._run(
            "SELECT tgenabled FROM pg_trigger WHERE tgname = 'approval_gate_hold' AND tgrelid = "
            "(SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            " WHERE n.nspname = %s AND c.relname = 'artifacts')", self.schema)
        if [row["tgenabled"] for row in found] not in (["O"], [b"O"]):
            raise RuntimeError("The hold on ERA's database is missing or switched off. Run install again and find out why.")

    def run(self, interval: float) -> None:
        last_seen = time.monotonic()
        while True:
            try:
                self.sync()
                last_seen = time.monotonic()
            except ChainUnavailable:
                if time.monotonic() - last_seen > self.max_outage:
                    self.withdraw_all()  # Approval that cannot be checked does not count.
            time.sleep(interval)


def main() -> None:
    config = json.loads(Path(sys.argv[1]).read_text())
    if sys.argv[2:3] == ["install"]:
        with psycopg.connect("") as admin:
            install(admin, config["era_schema"], sys.argv[3])
    elif sys.argv[2:3] == ["resubmit"]:
        if problem := Gate(config).resubmit(sys.argv[3]):
            raise SystemExit(f"Not proposed: {problem}")
    elif sys.argv[2:3] == ["submit-file"]:
        for artifact, outcome in Gate(config).submit_file(sys.argv[3]).items():
            print(f"{artifact}: {outcome}")
    else:
        Gate(config).run(config["interval"])


if __name__ == "__main__":
    main()

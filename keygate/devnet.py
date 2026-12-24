"""TEST ONLY: a local chain, a deployed registry, a running key service and throwaway accounts.

Every key here lives in this process. In real use each party holds its own, and humans sign on hardware.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak

from .chain import ARTIFACT, Registry
from .client import Agent, Author, ReviewDesk, ServiceAddress, SkillLoader
from .package import Store
from .protocol import CONTRACT_TYPES

ROOT = Path(__file__).parent.parent
SCOPE = keccak(text="team")
CRITERIA_TEXT = "Correct\nSafe\nIn scope"
CRITERIA = keccak(text=CRITERIA_TEXT)
OPTIONAL, REQUIRED, MANDATORY = 1, 2, 3
CONFIRMATIONS, MAX_BLOCK_AGE = 2, 6

_B32, _U256 = "bytes32", "uint256"
_TYPES = {
    "Review": [("itemId", _B32), ("passed", _U256), ("failed", _U256), ("commentHash", _B32), ("deadline", _U256)],
    **CONTRACT_TYPES,
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Devnet:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.people = {n: Account.create() for n in ("human-1", "human-2", "reviewer-1", "reviewer-2", "adviser", "agent-a", "agent-b", "agent-c")}
        self.store = Store(self.root / "store")
        self._processes: list[subprocess.Popen] = []
        anvil = os.environ.get("ANVIL") or shutil.which("anvil")
        if not anvil or not ARTIFACT.exists():
            raise SystemExit("Install Foundry (or set ANVIL to the anvil binary) and run `forge build` first.")
        port = _free_port()
        self.rpc = f"http://127.0.0.1:{port}"
        try:
            self._anvil = self._start([anvil, "--port", str(port), "--block-time", "1", "--mixed-mining", "--silent"])
            self._deploy()
            self._start_service()
        except BaseException:
            self.close()
            raise

    def _start(self, command: list[str], **kwargs) -> subprocess.Popen:
        process = subprocess.Popen(command, **kwargs)
        self._processes.append(process)
        return process

    def __enter__(self) -> Devnet:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        for process in reversed(self._processes):
            process.kill()
            process.wait()

    # ------------------------------------------------------------ set-up

    def _node(self, address: str = "0x" + "0" * 40) -> Registry:
        return Registry(self.rpc, address, confirmations=CONFIRMATIONS, max_block_age=MAX_BLOCK_AGE)

    def _deploy(self) -> None:
        w3 = self._node().w3
        deadline = time.time() + 15
        while not w3.is_connected():
            if time.time() > deadline:
                raise RuntimeError("anvil did not start")
            time.sleep(0.05)
        self.owner = w3.eth.accounts[0]  # Stands in for the human multisig.
        artifact = json.loads(ARTIFACT.read_text())
        factory = w3.eth.contract(abi=artifact["abi"], bytecode=artifact["bytecode"]["object"])
        receipt = w3.eth.wait_for_transaction_receipt(factory.constructor(self.owner).transact({"from": self.owner}))
        self.registry = self._node(receipt["contractAddress"])
        self.chain_id = w3.eth.chain_id
        self.set_policy()
        self.send(self.registry.contract.functions.setAuthor(SCOPE, self.people["agent-a"].address, True))

    def _start_service(self) -> None:
        self.config_path = self.root / "service.json"
        self.config = {
            "rpc": self.rpc, "registry": self.registry.address, "confirmations": CONFIRMATIONS,
            "max_block_age": MAX_BLOCK_AGE, "sweep_seconds": 0.5, "host": "127.0.0.1", "port": 0,
            "data_dir": str(self.root / "service"),
            "readers": {"0x" + SCOPE.hex(): [self.people["agent-b"].address]},
        }
        self.save_config()
        process = self._start([sys.executable, "-m", "keygate.service", str(self.config_path)], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        line = process.stdout.readline()
        if not line:
            raise RuntimeError("key service did not start")
        ready = json.loads(line)
        self.service = ServiceAddress(f"http://127.0.0.1:{ready['port']}", bytes.fromhex(ready["public_key"][2:]))

    def save_config(self) -> None:
        temporary = self.config_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.config))
        temporary.replace(self.config_path)

    def _client(self, kind, name: str):
        return kind(bytes(self.people[name].key), self._node(self.registry.address), self.service, self.store, SCOPE)

    def author(self, name: str = "agent-a") -> Author:
        return self._client(Author, name)

    def desk(self, name: str) -> ReviewDesk:
        return self._client(ReviewDesk, name)

    def agent(self, name: str) -> Agent:
        return Agent(name, self._client(SkillLoader, name))

    # ------------------------------------------------------------ contract actions

    def send(self, function) -> None:
        w3 = self.registry.w3
        receipt = w3.eth.wait_for_transaction_receipt(function.transact({"from": self.owner}))
        assert receipt["status"] == 1

    def confirm(self) -> None:
        """Wait until the last transaction is confirmed."""
        w3 = self.registry.w3
        target = w3.eth.block_number + CONFIRMATIONS
        while w3.eth.block_number < target:
            time.sleep(0.05)

    def _call(self, name: str, *args):
        return getattr(self.registry.contract.functions, name)(*args).call()

    def _sign(self, kind: str, who: str, **values) -> tuple[int, bytes]:
        deadline = self.registry.w3.eth.get_block("latest")["timestamp"] + 600
        domain = {"name": "KnowledgeRegistry", "version": "1", "chainId": self.chain_id, "verifyingContract": self.registry.address}
        types = {kind: [{"name": n, "type": t} for n, t in _TYPES[kind]]}
        message = encode_typed_data(domain, types, {**values, "deadline": deadline})
        return deadline, bytes(self.people[who].sign_message(message).signature)

    def set_policy(self, approval_seconds: int = 180 * 86400) -> None:
        seats = {"human-1": MANDATORY, "human-2": MANDATORY, "reviewer-1": REQUIRED, "reviewer-2": REQUIRED, "adviser": OPTIONAL}
        reviewers = [(self.people[name].address, tier) for name, tier in seats.items()]
        config = (2, 50, 3, 7 * 86400, approval_seconds, CRITERIA)
        self.send(self.registry.contract.functions.setPolicy(SCOPE, reviewers, config))

    def propose(self, content_hash: bytes, author: str = "agent-a", parent: bytes = bytes(32)) -> bytes:
        policy, attempt = self._call("currentPolicy", SCOPE), self._call("nextAttempt", SCOPE, content_hash)
        deadline, sig = self._sign("Propose", author, scope=SCOPE, contentHash=content_hash, parentHash=parent, policyId=policy, attempt=attempt)
        self.send(self.registry.contract.functions.propose(SCOPE, content_hash, parent, self.people[author].address, deadline, sig))
        return self._call("itemId", SCOPE, content_hash, policy, attempt)

    def review(self, item: bytes, who: str, passed: int = 7, failed: int = 0, *, location: str = "", comment: str = "") -> None:
        """Give a location and a comment to store real evidence. Otherwise the hash points to nothing."""
        note = self.desk(who).write_comment(location, item, comment) if location else keccak(text="evidence")
        deadline, sig = self._sign("Review", who, itemId=item, passed=passed, failed=failed, commentHash=note)
        self.send(self.registry.contract.functions.review(item, self.people[who].address, (passed, failed, note), deadline, sig))

    def decide(self, item: bytes, who: str, approve: bool = True) -> None:
        digest = self._call("getItem", item)[10]
        deadline, sig = self._sign("Decide", who, itemId=item, approve=approve, reviewsDigest=digest)
        self.send(self.registry.contract.functions.decide(item, self.people[who].address, approve, digest, deadline, sig))

    def approve(self, content_hash: bytes) -> bytes:
        item = self.propose(content_hash)
        for name in ("reviewer-1", "reviewer-2"):
            self.review(item, name)
        for name in ("human-1", "human-2"):
            self.decide(item, name)
        self.confirm()
        return item

    def withdraw(self, kind: str, content_hash: bytes, who: str) -> None:
        """kind is Suspend, Revoke or Lift."""
        policy, round_ = self._call("currentPolicy", SCOPE), self._call("suspensionRound", SCOPE, content_hash)
        deadline, sig = self._sign(kind, who, scope=SCOPE, contentHash=content_hash, policyId=policy, round=round_)
        function = {"Suspend": "suspend", "Revoke": "revoke", "Lift": "liftSuspension"}[kind]
        self.send(self.registry.contract.functions[function](SCOPE, content_hash, self.people[who].address, deadline, sig))

    def review_tool_config(self) -> dict:
        """Configuration for the review tool, with a funded account that pays its transaction fees."""
        relayer = Account.create()
        self.registry.w3.eth.send_transaction({"from": self.owner, "to": relayer.address, "value": 10**19})
        (self.root / "relayer.key").write_text(relayer.key.hex())
        (self.root / "criteria.txt").write_text(CRITERIA_TEXT)
        return {
            "rpc": self.rpc, "registry": self.registry.address, "confirmations": CONFIRMATIONS,
            "max_block_age": MAX_BLOCK_AGE, "from_block": 0, "scopes": ["team"],
            "criteria_file": str(self.root / "criteria.txt"), "relayer_key_file": str(self.root / "relayer.key"),
            "service_url": self.service.url, "service_public_key": "0x" + self.service.public_key.hex(),
            "store": str(self.store.root), "data_dir": str(self.root / "review-tool"), "host": "127.0.0.1", "port": 0,
        }

    def set_mining(self, seconds: int) -> None:
        self.registry.w3.provider.make_request("evm_setIntervalMining", [seconds])

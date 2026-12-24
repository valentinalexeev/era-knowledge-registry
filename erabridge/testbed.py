"""TEST ONLY: a throwaway Postgres and a real ERA server beside the local chain and key service.

Needs ERA_REPO (a checkout of ERA) and ERA_PYTHON (a Python with ERA's requirements).
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg

from keygate.client import SkillLoader
from keygate.devnet import ROOT, SCOPE, Devnet, _free_port

from .agent import EraClient, GuardedEra
from .gate import Gate, install, source_line


AGENT_PYTHON = "/usr/bin/python3"  # Any Python that the agent's account may run.


def available() -> bool:
    return bool(os.environ.get("ERA_REPO") and os.environ.get("ERA_PYTHON") and _postgres())


def _postgres() -> str | None:
    found = shutil.which("initdb") or next(iter(sorted(map(str, Path("/usr/lib/postgresql").glob("*/bin/initdb")))), None)
    return str(Path(found).parent) if found else None


def agent_loader(net: Devnet) -> SkillLoader:
    return SkillLoader(bytes(net.people["agent-b"].key), net._node(net.registry.address), net.service, net.store, SCOPE)


class Postgres:
    """Listens on this computer only. Postgres refuses to run as root, so root hands it to the postgres account."""

    def __init__(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="era-test-pg-"))
        self._as = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []
        if self._as:
            shutil.chown(self.folder, "postgres")
        self.port, self._bin, data = _free_port(), _postgres(), str(self.folder / "data")
        self._run("initdb", "-D", data, "-U", "admin", "-A", "trust", "-E", "UTF8", "--no-sync")
        options = f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off"
        self._run("pg_ctl", "-D", data, "-l", str(self.folder / "log"), "-o", options, "-w", "start")
        with psycopg.connect(self.dsn("admin", "postgres"), autocommit=True) as admin:
            for role in ("era", "gate"):
                admin.execute(f"CREATE ROLE {role} LOGIN")
            admin.execute("CREATE DATABASE era OWNER era")

    def _run(self, program: str, *args: str) -> None:
        subprocess.run([*self._as, f"{self._bin}/{program}", *args], check=True, stdout=subprocess.DEVNULL, cwd="/")

    def dsn(self, role: str, database: str = "era") -> str:
        return f"host=127.0.0.1 port={self.port} user={role} dbname={database}"

    def close(self) -> None:
        self._run("pg_ctl", "-D", str(self.folder / "data"), "-m", "immediate", "stop")
        shutil.rmtree(self.folder)


class Era:
    """One ERA server in one mode, with the gate installed."""

    def __init__(self, net: Devnet, postgres: Postgres, mode: str, name: str = "era") -> None:
        self.net, self.mode, self.folder = net, mode, net.root / f"{name}-{mode}"
        self.folder.mkdir()
        self._environment = {
            **os.environ, "ERA_PG_HOST": "127.0.0.1", "ERA_PG_PORT": str(postgres.port), "ERA_PG_USER": "era",
            "ERA_PG_PASSWORD": "unused", "ERA_PG_DBNAME": "era", "ERA_PG_SSLMODE": "disable"}
        self.schema = self._start()
        self.admin = psycopg.connect(postgres.dsn("admin"), autocommit=True)
        self.admin.execute(f'SET search_path TO "{self.schema}"')
        install(self.admin, self.schema, "gate")
        review = net.review_tool_config()
        (self.folder / "author.key").write_text(net.people["agent-a"].key.hex())
        self.gate_config = {
            **{k: review[k] for k in ("rpc", "registry", "confirmations", "max_block_age", "relayer_key_file",
                                      "service_url", "service_public_key", "store")},
            "scope": "team", "era_schema": self.schema, "era_namespace": "team", "database": postgres.dsn("gate"),
            "author_key_file": str(self.folder / "author.key"), "max_outage": 0, "interval": 1}
        self.gate = Gate(self.gate_config)
        self._connect()
        self._tasks, self.task_class = 0, "dispatch"

    def _start(self) -> str:
        with open(self.folder / "log", "a") as log:
            self._server = subprocess.Popen(
                [os.environ["ERA_PYTHON"], str(Path(__file__).parent / "testera.py"), os.environ["ERA_REPO"], str(self.folder), self.mode],
                env=self._environment, stdout=subprocess.PIPE, stderr=log, text=True)
        line = self._server.stdout.readline()
        if not line:
            raise RuntimeError((self.folder / "log").read_text()[-3000:])
        return json.loads(line)["schema"]

    def _connect(self) -> None:
        self.writer, self.reader = EraClient(self.folder / "writer.json"), EraClient(self.folder / "reader.json")
        self.agent = GuardedEra(self.reader, agent_loader(self.net), "team")

    def restart(self) -> None:
        self.close()
        self._start()
        self._connect()

    def close(self) -> None:
        self._server.kill()
        self._server.wait()

    # ------------------------------------------------------------ on this computer

    def start_guard(self, *imported: str) -> dict:
        """Stop the network server, and serve this ERA to the account `nobody` through the local guard."""
        self.close()
        code = (
            "import sys; from era.hosts.standalone_session import StandaloneSession\n"
            "with StandaloneSession(sys.argv[1]) as owner:\n"
            "    for task in owner.status()['tasks'] if owner.binding else []:\n"
            "        if task['state'] == 'running': owner.interrupt_task(task['task_key'])\n"
            "    if owner.binding: owner.service.off(owner.binding['session_id'])")
        script = self.folder / "off.py"
        script.write_text(code)
        python = self.folder / "era-python"
        testera = Path(__file__).parent / "testera.py"
        python.write_text(f'#!/bin/sh\nexec "{os.environ["ERA_PYTHON"]}" "{testera}" "{os.environ["ERA_REPO"]}" run "$@"\n')
        python.chmod(0o700)
        settings = json.loads((self.folder / "settings.json").read_text())
        subprocess.run([str(python), str(script), settings], env=self._environment, check=True, capture_output=True)
        self.public = Path(tempfile.mkdtemp(prefix="era-test-agent-"))
        self.public.chmod(0o755)
        shutil.copy(Path(__file__).parent / "localclient.py", self.public)
        key = self.folder / "agent-b.key"
        key.write_text(self.net.people["agent-b"].key.hex())
        state = self.folder / "guard"
        state.mkdir()
        config = {
            **{k: self.gate_config[k] for k in (
                "rpc", "registry", "confirmations", "max_block_age", "service_url", "service_public_key", "store", "scope")},
            "agent_key_file": str(key), "era_python": str(python), "state_dir": str(state), "socket": str(self.public / "socket"),
            "allowed_users": [pwd.getpwnam("nobody").pw_uid], "era_desktop_config": settings}
        if imported:
            made = subprocess.run(
                [os.environ["ERA_PYTHON"], str(testera), os.environ["ERA_REPO"], "imported", str(self.folder), "mcp-session", *imported],
                env=self._environment, check=True, capture_output=True, text=True)
            self.imported = json.loads(made.stdout.splitlines()[-1])
            config["era_mcp_config"] = self.imported["config"]
        self.guard_config = self.folder / "guard.json"
        self.guard_config.write_text(json.dumps(config))
        self._guard = subprocess.Popen(
            [sys.executable, "-m", "erabridge.local", str(self.guard_config)], cwd=ROOT, env=self._environment, stdout=subprocess.PIPE, text=True)
        if self._guard.stdout.readline() != "ready\n":
            raise RuntimeError("The local guard did not start")
        return config

    def stop_guard(self) -> None:
        self._guard.kill()
        self._guard.wait()
        shutil.rmtree(self.public)

    def as_agent(self, *arguments: str, **options) -> subprocess.CompletedProcess:
        """Run a program under the agent's account, which has none of ERA's settings."""
        environment = {"PATH": os.defpath, "CODEX_THREAD_ID": "11111111-2222-4333-8444-555555555555"}
        account = pwd.getpwnam("nobody")
        return subprocess.run(
            arguments, user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd=self.public, env=environment,
            capture_output=True, text=True, timeout=90, **options)

    def desktop(self, *arguments: str) -> dict:
        done = self.as_agent(AGENT_PYTHON, str(self.public / "localclient.py"), str(self.public / "socket"), *arguments)
        if not done.stdout:
            raise RuntimeError(done.stderr[-2000:])
        return json.loads(done.stdout)

    @contextlib.contextmanager
    def mcp(self):
        """One MCP connection under the agent's account: yields the two setup answers and a function that calls the tool."""
        account = pwd.getpwnam("nobody")
        command = [AGENT_PYTHON, str(self.public / "localclient.py"), str(self.public / "socket"), "mcp"]
        with subprocess.Popen(
                command, user=account.pw_uid, group=account.pw_gid, extra_groups=[], cwd=self.public, env={"PATH": os.defpath},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            numbers = itertools.count(1)

            def ask(method: str, params: dict) -> dict:
                message = {"jsonrpc": "2.0", "id": next(numbers), "method": method, "params": params}
                process.stdin.write(json.dumps(message).encode() + b"\n")
                process.stdin.flush()
                return json.loads(process.stdout.readline())

            def call(action: str, **payload) -> dict:
                arguments = {"action": action, "payload": json.dumps({"session_id": "mcp-session", **payload})}
                return json.loads(ask("tools/call", {"name": "era_session", "arguments": arguments})["result"]["content"][0]["text"])

            start = ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
            process.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
            yield start, ask("tools/list", {}), call
            process.stdin.close()

    def chat(self, *lines: str) -> list:
        """ERA's terminal chat with a stand-in for Codex. Returns what the working model received for each user message."""
        folder = Path(__file__).parent
        codex, home = self.folder / "codex", self.folder / f"worker-{time.time_ns()}"
        codex.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{folder / "testcodex.py"}" "$@"\n')
        codex.chmod(0o700)
        settings = json.loads((self.folder / "settings.json").read_text())
        done = subprocess.run(
            [str(self.folder / "era-python"), str(folder / "erachat.py"), sys.executable, str(self.guard_config), "--config", settings,
             "--project", str(self.folder), "--worker-home", str(home), "--codex-executable", str(codex)],
            input="\n".join([*lines, "/exit", ""]), env=self._environment, cwd=ROOT, capture_output=True, text=True, timeout=100)
        if done.returncode or not (home / "seen.jsonl").exists():
            raise RuntimeError(done.stdout[-1500:] + done.stderr[-1500:])
        return [json.loads(line) for line in (home / "seen.jsonl").read_text().splitlines()]

    def _open(self, client, name: str) -> dict:
        self._tasks += 1
        scope = {"session": "s", "task": f"{name}-{self._tasks}"}
        client({**scope, "action": "open", "text": "Prepare an audit", "deadline": time.time() + 600, "class_hint": self.task_class})
        return scope

    def learn(self, text: str) -> tuple[str, int]:
        """An agent reports experience to ERA, and ERA admits it."""
        scope = self._open(self.writer, "write")
        if self.mode == "bastion":
            self.writer({**scope, "action": "query"})
        reply = self.writer({
            **scope, "action": "report", "operation": scope["task"], "outcome": "success", "journal": "checked",
            "result": "ok", "experience_candidates": [text]})
        if len(reply.get("admitted", [])) != 1:
            raise RuntimeError(f"ERA did not admit the item: {reply}")
        return reply["admitted"][0]["id"], reply["admitted"][0]["version"]

    def ask(self, client=None) -> dict:
        """A new task that asks for matching experience."""
        client = client or self.agent.request
        return client({**self._open(client, "read"), "action": "query"})

    def row(self, artifact: str) -> dict:
        cursor = self.admin.execute(f'SELECT to_jsonb(a) FROM "{self.schema}".artifacts a WHERE id = %s', (artifact,))
        return cursor.fetchone()[0]

    def submission(self, artifact: str) -> dict:
        cursor = self.admin.execute(
            "SELECT to_jsonb(s) FROM approval_gate.submissions s WHERE era_schema = %s AND artifact = %s", (self.schema, artifact))
        found = cursor.fetchone()[0]
        return {**found, "content_hash": bytes.fromhex(found["content_hash"][2:])}

    def approve(self, artifact: str) -> bytes:
        """Reviewers and both humans approve what the gate proposed."""
        content_hash = self.submission(artifact)["content_hash"]
        call = self.net._call
        item = call("itemId", SCOPE, content_hash, call("currentPolicy", SCOPE), call("nextAttempt", SCOPE, content_hash))
        for name in ("reviewer-1", "reviewer-2"):
            self.net.review(item, name)
        for name in ("human-1", "human-2"):
            self.net.decide(item, name)
        self.net.confirm()
        return content_hash


__all__ = ["Devnet", "Era", "Postgres", "agent_loader", "available", "source_line"]

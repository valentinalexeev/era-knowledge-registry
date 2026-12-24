"""Guards ERA's local connections: its MCP server, its desktop command and its terminal chat.

    python -m erabridge.local config.json            serve agents on this computer through a socket
    python -m erabridge.local config.json filter     clean replies for the terminal chat (started by erachat.py)

An agent that shares an account with ERA could simply run ERA itself, or read its database password. So this runs
under its own account, which owns ERA's settings and the agent's signing key. Agents run under another account and
use localclient.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .agent import GuardedEra, make_loader
from .gate import imported

MAX_LINE = 1 << 22
_READS = {
    "query", "query_v2", "query_reference_v2", "reconcile_query_v2", "retry_encoding", "answer_clarification", "follow_up",
    "ask", "retry-encoding", "answer-clarification", "clarify", "follow-up",
}
# What the desktop command accepts. Contents travel instead of file names: otherwise an agent could make this account read any file.
_DESKTOP = {
    "status": (), "ask": ("task-key", "text", "budget"), "retry-encoding": ("task-key", "recovery-id"),
    "answer-clarification": ("task-key", "clarification-id", "answer"), "clarify": ("task-key", "clarification-id", "choice-id"),
    "follow-up": ("task-key", "query", "observation-event-id", "observation-file"), "finish": ("task-key", "report-file"),
    "interrupt": ("task-key",),
}
_METHODS = {"initialize", "ping", "tools/list", "tools/call", "notifications/initialized", "notifications/cancelled"}
_HELP = (
    "Find skills that humans approved for your task. ERA picks them; only approved text is shown, in `skills`. `refused` lists "
    "items that fit but are not approved. Usual order: status, open_task_v2, context_v2, query_v2, do and check the work, "
    "close_query_task_v2. payload is a JSON object as text and always holds session_id. Further fields: "
    "open_task_v2: task_key, text, deadline (Unix seconds). context_v2: task_key. query_v2: task_key, request_id, question, "
    "context_revision, deadline. query_validity_v2 and query_reference_v2: task_key, query_id. record_query_delivery_v2: task_key, "
    "query_id, event_id. query_effect_v2: task_key, query_id, event_id, material_id, version, claim. close_query_task_v2: task_key, "
    "event_id, outcome (success, failure, unknown or interrupted). query_status_v2: task_key. Use a new request_id for a new question."
)
_ACTIONS = [
    "status", "open_task_v2", "context_v2", "query_v2", "query_validity_v2", "query_reference_v2", "record_query_delivery_v2",
    "query_effect_v2", "close_query_task_v2", "query_task_status_v2", "query_status_v2", "query_receipt_v2", "reconcile_query_v2",
    "checkpoint", "interrupt", "reconcile", "off",
]
_TOOL = {
    "name": "era_session", "description": _HELP,
    "inputSchema": {
        "type": "object", "required": ["action", "payload"], "additionalProperties": False,
        "properties": {"action": {"type": "string", "enum": _ACTIONS}, "payload": {"type": "string"}},
    },
}


class Refused(ValueError):
    """The agent asked for something that the guard does not pass on."""


def _object(raw: object) -> dict:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        value = None
    return value if isinstance(value, dict) else {}


class Session:
    """One MCP connection: a filter between an agent and its own copy of ERA's MCP server."""

    def __init__(self, guard: GuardedEra, session_id: str) -> None:
        self._guard, self._session_id = guard, session_id
        self._open: dict[object, tuple[str, str]] = {}  # Request ID: method and action.
        self._replies: dict[str, dict] = {}
        self._lock = threading.Lock()

    def outgoing(self, raw: bytes) -> tuple[bytes | None, dict | None]:
        """A line from the agent: what to send to ERA, or what to answer at once."""
        message = _object(raw)
        method, number, action = message.get("method"), message.get("id"), ""
        if method not in _METHODS:
            answer = {"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "Not available through the guard"}}
            return None, answer if type(number) in (int, str) and "method" in message else None
        if method == "tools/call":
            params = message.get("params")
            arguments = params.get("arguments") if isinstance(params, dict) else None
            if not isinstance(arguments, dict) or params.get("name") != "era_session" or arguments.get("action") not in _ACTIONS:
                return None, {"jsonrpc": "2.0", "id": number, "error": {"code": -32602, "message": "Unknown tool or action"}}
            action = arguments["action"]
            if action == "record_query_delivery_v2":
                payload = _object(arguments.get("payload"))
                # ERA wants its own reply back word for word, but the agent never had it.
                payload["response"] = self._replies.get(str(payload.get("query_id")), {})
                arguments["payload"] = json.dumps(payload)
        if not method.startswith("notifications/"):
            with self._lock:
                if type(number) not in (int, str) or number in self._open:
                    return None, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Bad request ID"}}
                self._open[number] = method, action
        return json.dumps(message).encode() + b"\n", None

    def incoming(self, raw: bytes) -> dict | None:
        """A line from ERA: what the agent may see of it."""
        message = _object(raw)
        if message.get("method") == "notifications/progress":
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            token, progress = params.get("progressToken"), params.get("progress")
            known = type(token) in (int, str) and token in self._open and type(progress) in (int, float)
            return {
                "jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": token, "progress": progress},
            } if known else None
        number = message.get("id")
        with self._lock:
            method, action = self._open.pop(number, (None, "")) if type(number) in (int, str) and "method" not in message else (None, "")
        if method is None:
            return None
        result = message.get("result")
        if not isinstance(result, dict):
            return {"jsonrpc": "2.0", "id": number, "error": {"code": -32603, "message": "ERA refused the request"}}
        return {"jsonrpc": "2.0", "id": number, "result": self._result(method, action, result)}

    def _result(self, method: str, action: str, result: dict) -> dict:
        if method == "initialize":
            version = result.get("protocolVersion")
            return {
                "protocolVersion": version if isinstance(version, str) and len(version) <= 20 else "", "capabilities": {"tools": {}},
                "serverInfo": {"name": "era-approved", "version": "1"},
                "instructions": f"Use the tool with this session_id: {self._session_id}",
            }
        if method == "tools/list":
            return {"tools": [_TOOL]}
        if method == "ping":
            return {}
        content = result.get("content")
        first = content[0] if isinstance(content, list) and content and isinstance(content[0], dict) else {}
        reply = _object(first.get("text")) or {"error": "unusable_reply_from_era"}
        safe = self._guard.clean(reply, read=action in _READS)
        if action == "query_v2" and isinstance(reply.get("query_id"), str) and not safe["refused"]:
            self._replies[reply["query_id"]] = reply
        return {"content": [{"type": "text", "text": json.dumps(safe, ensure_ascii=False)}], "isError": "error" in reply}


class LocalGuard:
    def __init__(self, config: dict) -> None:
        self._config = config
        self._python = config["era_python"]
        self._desktop, self._mcp = (
            json.loads(Path(config[k]).read_text("utf-8-sig")) if config.get(k) else None for k in ("era_desktop_config", "era_mcp_config"))
        self._state = Path(config["state_dir"])
        self._loader = make_loader(config)

    def guard(self, namespace: str) -> GuardedEra:
        return GuardedEra(_no_network, self._loader, namespace)

    # ------------------------------------------------------------ requests

    def handle(self, connection: socket.socket) -> None:
        with connection, connection.makefile("rb") as lines, connection.makefile("wb") as out:
            hello = _object(lines.readline(MAX_LINE))
            if hello.get("open") == "mcp" and self._mcp:
                self._serve_mcp(lines, out)
                return
            try:
                reply = self.desktop(hello)
            except Refused as error:
                reply = {"error": str(error)}
            out.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")

    def desktop(self, request: dict) -> dict:
        """Run one of ERA's desktop commands and clean its answer."""
        action, options, contents = request.get("open"), request.get("options"), request.get("contents")
        thread, project = request.get("thread"), request.get("project")
        if not self._desktop or action not in _DESKTOP or not isinstance(options, dict) or not isinstance(contents, dict):
            raise Refused("unknown_request")
        if set(options) - set(_DESKTOP[action]) or set(contents) - {k for k in _DESKTOP[action] if k.endswith("-file")}:
            raise Refused("unknown_option")
        if any(k.endswith("-file") for k in options) or not all(
                isinstance(v, str) and "\0" not in v for v in [thread, project, *options.values(), *contents.values()]):
            raise Refused("bad_option")
        # ERA tells projects apart by their folder. The agent's own folder may not be readable here, so a stand-in is used.
        folder = self._state / "projects" / hashlib.sha256(project.encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self._state) as files:
            arguments = [f"--{name}={value}" for name, value in options.items()]
            for name, value in contents.items():
                (Path(files) / name).write_text(value, "utf-8")
                arguments.append(f"--{name}={files}/{name}")
            command = [
                self._python, "-I", "-B", "-m", "era.hosts.desktop_session", "--config", self._config["era_desktop_config"], action, *arguments]
            try:
                done = subprocess.run(
                    command, cwd=folder, env={**os.environ, "CODEX_THREAD_ID": thread}, stdin=subprocess.DEVNULL, capture_output=True, timeout=3700)
            except (OSError, subprocess.TimeoutExpired):
                raise Refused("era_did_not_answer") from None
        lines = (done.stdout if done.returncode == 0 else done.stderr).strip().splitlines()
        reply = _object(lines[-1]) if lines else {}
        return self.guard(self._desktop["namespace"]).clean(reply or {"error": "unusable_reply_from_era"}, read=action in _READS and done.returncode == 0)

    def _serve_mcp(self, lines, out) -> None:
        session = Session(self.guard(imported(self._mcp["namespace"])), self._mcp["host_binding"]["session_id"])
        era = subprocess.Popen(
            [self._python, "-I", "-B", "-m", "era.hosts.terminal_cli", "serve", "--config", self._config["era_mcp_config"]],
            cwd=self._state, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        writing = threading.Lock()

        def send(message: dict | None) -> None:
            if message is not None:
                with writing:
                    out.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                    out.flush()

        def from_agent() -> None:
            try:
                while (raw := lines.readline(MAX_LINE)).endswith(b"\n"):
                    forward, answer = session.outgoing(raw)
                    send(answer)
                    if forward:
                        era.stdin.write(forward)
                        era.stdin.flush()
            except OSError:
                pass
            finally:
                era.terminate()  # The agent has gone. ERA keeps its journal, as it does when any MCP client stops.

        threading.Thread(target=from_agent, daemon=True).start()
        try:
            while (raw := era.stdout.readline(MAX_LINE)).endswith(b"\n"):
                send(session.incoming(raw))
        except OSError:
            pass
        finally:
            era.kill()
            era.wait()

    # ------------------------------------------------------------ service

    def serve(self) -> None:
        users = set(self._config["allowed_users"])
        if not users or os.geteuid() in users:
            raise SystemExit("allowed_users must list the agent's account, and that must not be the account of this service.")
        for name in ("era_desktop_config", "era_mcp_config", "agent_key_file", "state_dir"):
            if self._config.get(name):
                path = Path(self._config[name]).resolve()
                _require_private(path.parent if name.startswith("era_") else path)  # ERA keeps its data beside its settings.
        path = Path(self._config["socket"])
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            path.chmod(0o666)  # Who may connect is decided below, by account.
            server.listen()
            print("ready", flush=True)
            while True:
                connection, _ = server.accept()
                _, user, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if user not in users:
                    connection.close()
                    continue
                threading.Thread(target=self.handle, args=(connection,), daemon=True).start()

    def filter(self) -> None:
        """One JSON request per line on standard input, one clean reply per line on standard output."""
        for raw in sys.stdin.buffer:
            request = _object(raw)
            namespace = request["namespace"] if request["profile"] == "standalone" else imported(request["namespace"])
            safe = self.guard(namespace).clean(request["reply"], read=request["action"] in _READS)
            print(json.dumps(safe, ensure_ascii=True), flush=True)


def _no_network(request: dict) -> dict:
    raise RuntimeError("local replies are cleaned, not requested")


def _require_private(path: Path) -> None:
    """Refuse to start when another account could read ERA's settings or the signing key."""
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid == os.geteuid() and not info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            return
    raise SystemExit(f"Other accounts may be able to read {path}. Put it in a folder of this account with mode 700.")


def main() -> None:
    config = Path(sys.argv[1]).resolve()
    guard = LocalGuard(json.loads(config.read_text()))
    if sys.argv[2:] == ["filter"]:
        guard.filter()
    else:
        guard.serve()


if __name__ == "__main__":
    main()

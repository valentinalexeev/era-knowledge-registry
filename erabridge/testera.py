"""TEST ONLY: runs ERA's real programs with offline stand-ins for its models. Runs under ERA's own Python:

ERA_PYTHON testera.py ERA_REPOSITORY FOLDER MODE       start the network server; prints one JSON line when ready
ERA_PYTHON testera.py ERA_REPOSITORY run ... -m M ...  run one of ERA's modules, or a script when there is no -m
ERA_PYTHON testera.py ERA_REPOSITORY imported FOLDER SESSION TEXT...   make an MCP profile with an imported memory file
"""

import hashlib
import json
import runpy
import sys
import threading
import time
from pathlib import Path


def replace_models() -> None:
    from era.experience import memory
    from era.models import model_transport
    from tests.test_network_receipt_recovery import Local

    # Local commands cannot name the class of a task, and ERA's stub has no answer for that question.
    memory.resolve_class = lambda *a, **k: {"class_key": "dispatch", "is_new": False, "confidence": 1.0, "topic": "dispatch"}

    class Models(Local):
        """ERA's own test stub, plus answers for the single FA of Solo and Anarchy: accept and return everything."""

        def complete(self, request, *, deadline, is_active):
            try:
                last = _first_json(request["messages"][-1]["content"])
                page = last.get("tool_observation") or last.get("inventory_page") or {"cards": last["complete_admitted_inventory"]}
            except (ValueError, KeyError, AttributeError):
                page = None
            if page:  # The search of the MCP profile: read every card, then select every card.
                question = _first_json(request["messages"][1]["content"])["question"]
                reply = {"action": "read", "ids": [card["id"] for card in page["cards"]]}
                if page.get("action") == "read":
                    reply = {"action": "select", "selections": [
                        {"id": card["id"], "version": card["version"], "body_quote": card["body"], "coverage": [question],
                         "body_sha256": hashlib.sha256(card["body"].encode()).hexdigest(), "reason": "Fits."} for card in page["cards"]]}
                return _answer(request, reply)
            schema = request.get("response_format", {}).get("json_schema", {})
            if not schema.get("name", "").startswith("era_fa_"):
                return super().complete(request, deadline=deadline, is_active=is_active)
            packet, reply = json.loads(request["messages"][1]["content"]), {}
            for name, spec in schema["schema"]["properties"].items():
                if name == "ids":
                    reply[name] = [card["id"] for card in packet["cards"]]
                elif name == "decision":
                    reply[name] = "new"
                else:
                    reply[name] = "" if "" in spec.get("enum", [""]) else spec["enum"][0]
            return _answer(request, reply)

    model_transport.create_transport = lambda *a, **k: Models()


def _first_json(text: str) -> object:
    return json.JSONDecoder().raw_decode(text)[0]  # ERA may add text after it.


def _answer(request: dict, reply: dict) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": json.dumps(reply)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 30, "completion_tokens": 25},
        "_era_transport": {
            "backend": "openrouter", "model": request["model"], "status": "completed",
            "physical_attempts": 1, "client_requests": 1, "cost_usd": None},
    }


def run() -> None:
    replace_models()
    if "-m" in sys.argv:
        sys.argv = sys.argv[sys.argv.index("-m") + 1:]
        runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
    else:
        sys.argv = sys.argv[3:]
        runpy.run_path(sys.argv[0], run_name="__main__")


def make_imported(folder: Path, session: str, texts: list[str]) -> None:
    from era.hosts import terminal_cli
    from tests.test_query_verification import _card, _publish

    made = terminal_cli.initialize(
        folder / "mcp", "team", model_backend="openrouter", context_tokens=262144, max_output_tokens=4096,
        role_models={role: {"model": "local-" + role} for role in ("fa", "worker")})
    path = Path(made["config"])
    config = json.loads(path.read_text())
    cards = [_card(number, text) for number, text in enumerate(texts)]
    store = json.loads(_publish(folder, cards).read_text())
    store["namespace"] = "team"
    target = folder / "mcp" / "memory" / "test" / "materials.json"
    target.parent.mkdir()
    target.write_text(json.dumps(store))
    config.update(memory_path=str(target), memory_sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    path.write_text(json.dumps(config))
    bound = terminal_cli.activate(
        path, session_id=session, project_id="project", project_path=folder, client="test", build="1", output=folder / "mcp" / "bound.json")
    print(json.dumps({"config": bound["config"], "file": str(target)}))


def main() -> None:
    repo, mode = Path(sys.argv[1]), sys.argv[3]
    sys.path[:0] = [str(repo / "src"), str(repo)]
    if sys.argv[2] == "run":
        return run()
    if sys.argv[2] == "imported":
        return make_imported(Path(mode), sys.argv[4], sys.argv[5:])
    folder = Path(sys.argv[2])
    from era.foundation import config
    from era.hosts import network
    from era.hosts.network_owner import NetworkOwner
    from era.hosts.standalone_session import StandaloneSession, initialize
    from era.storage import pg_schema
    from tests.test_network_receipt_recovery import _certificates

    replace_models()
    models = {
        "model_backend": "openrouter", "role_models": {k: {"model": "local-" + k} for k in ("fa", "worker")},
        "context_tokens": 262144, "max_output_tokens": 4096}
    saved = folder / "settings.json"
    if not saved.exists():
        # Without collection, Bastion skips the interview that its test stub cannot answer. Solo and Anarchy need it to publish.
        made = initialize(folder / "owner", "team", models, collect_experience=mode != "bastion", memory_mode=mode)
        saved.write_text(json.dumps(made["config"]))
    settings = json.loads(saved.read_text())
    ids = _certificates(folder)
    grants = {
        ids[name]: {"namespace": "team", "client": name, "agent": name, "permissions": ["read", "publish", "revoke"]}
        for name in ("writer", "reader")}
    (folder / "grants.json").write_text(json.dumps({"clients": grants}))
    with StandaloneSession(settings) as owner, network._Server(("127.0.0.1", 0), network._Handler) as server:
        server.memory = NetworkOwner(owner, folder / "grants.json")
        server.context = network._tls(folder / "ca.pem", folder / "server.pem", folder / "server.key", server=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for name in ("writer", "reader"):
            (folder / f"{name}.json").write_text(json.dumps({
                "endpoint": f"https://127.0.0.1:{server.server_port}", "namespace": "team",
                "ca": "ca.pem", "cert": f"{name}.pem", "key": f"{name}.key"}))
        print(json.dumps({"schema": pg_schema.schema_name(config.DB_PATH)}), flush=True)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    main()

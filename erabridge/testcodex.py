"""TEST ONLY: stands in for Codex in ERA's terminal chat. It has no model.

For each user message it calls ERA's tool as a model would, and saves what the model would have received.
"""

import json
import os
import sys
from pathlib import Path

seen = Path(os.environ["CODEX_HOME"]) / "seen.jsonl"


def send(message: dict) -> None:
    print(json.dumps(message), flush=True)


def receive() -> dict:
    line = sys.stdin.readline()
    return json.loads(line) if line else sys.exit()


def call(turn: str, number: int, action: str, payload: dict) -> object:
    params = {"threadId": "thread-1", "turnId": turn, "tool": "era_session", "arguments": {"action": action, "payload": payload}}
    send({"id": f"{turn}-{number}", "method": "item/tool/call", "params": params})
    reply = receive()
    return json.loads(reply["result"]["contentItems"][0]["text"]) if "result" in reply else reply


turns = 0
while True:
    request = receive()
    method = request.get("method")
    if method == "initialize":
        send({"id": request["id"], "result": {"userAgent": "test"}})
    elif method == "thread/start":
        send({"id": request["id"], "result": {"thread": {"id": "thread-1"}}})
    elif method == "turn/start":
        turns += 1
        turn = f"turn-{turns}"
        send({"id": request["id"], "result": {"turn": {"id": turn}}})
        replies = [
            call(turn, 1, "open_task", {}), call(turn, 2, "query", {}), call(turn, 3, "status", {}), call(turn, 4, "follow_up", {"query": "x"}),
            call(turn, 5, "report_result", {"outcome": "success", "journal": "checked", "result": "ok"})]
        with seen.open("a") as file:
            file.write(json.dumps(replies) + "\n")
        send({"method": "turn/completed", "params": {"threadId": "thread-1", "turn": {"id": turn, "status": "completed"}}})

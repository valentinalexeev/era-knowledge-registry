"""Starts ERA's terminal chat with the guard between ERA and the working model. Run it with ERA's own Python:

    ERA_PYTHON erachat.py GUARD_PYTHON guard.json --config owner-session.json --project FOLDER

It takes the options of ERA's `era-terminal chat`. ERA's code is not changed: the chat asks one function for its ERA
connection, and this program puts a filter around what that function returns.
"""

import json
import re
import subprocess
import sys
import threading
from pathlib import Path


class Filter:
    """The guard runs in another process, because it needs packages that ERA's Python does not have."""

    def __init__(self, python: str, config: str) -> None:
        self._process = subprocess.Popen(
            [python, "-m", "erabridge.local", str(Path(config).resolve()), "filter"], cwd=Path(__file__).resolve().parent.parent,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._lock = threading.Lock()

    def __call__(self, request: dict) -> dict:
        with self._lock:
            self._process.stdin.write(json.dumps(request).encode() + b"\n")
            self._process.stdin.flush()
            line = self._process.stdout.readline()
        if not line:
            raise ValueError("The guard stopped, so nothing from ERA can be shown.")
        return json.loads(line)


def guarded(create_host, clean: Filter):
    def create(config_path, *args):
        host, config = create_host(config_path, *args), json.loads(Path(config_path).read_text("utf-8-sig"))
        profile = "standalone" if config["schema"] == "era-standalone-session-v1" else "query"
        ask_era = host.call

        def call(action: str, payload: object) -> dict:
            try:
                reply = ask_era(action, payload)
            except Exception as error:
                code = str(error).split(":")[0]
                reply = {"error": code if re.fullmatch("[a-z][a-z0-9_]{0,100}", code) else type(error).__name__}
            return clean({"action": action, "profile": profile, "namespace": config["namespace"], "reply": reply})

        host.call = call
        return host

    return create


def main() -> int:
    python, config, *arguments = sys.argv[1:]
    from era.hosts import terminal_chat, terminal_host

    terminal_host.create_host = guarded(terminal_host.create_host, Filter(python, config))
    return terminal_chat.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())

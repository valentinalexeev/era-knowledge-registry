"""What an agent on this computer runs in place of ERA's own programs. Needs only Python itself.

    python localclient.py SOCKET mcp                          an MCP server on standard input and output
    python localclient.py SOCKET ask --task-key K --text T    ERA's desktop commands, with ERA's options

It holds no keys and no ERA settings. The guard at the other end of the socket decides what comes back.
"""

import json
import os
import shutil
import socket
import sys
import threading
from pathlib import Path


def main() -> int:
    path, action, *rest = sys.argv[1:]
    with socket.socket(socket.AF_UNIX) as guard:
        guard.connect(path)
        if action == "mcp":
            guard.sendall(b'{"open": "mcp"}\n')
            threading.Thread(target=_send, args=(guard,), daemon=True).start()
            _receive(guard)
            return 0
        options, contents = {}, {}
        if len(rest) % 2 or not all(name.startswith("--") for name in rest[::2]):
            raise SystemExit("Write each option as --name value")
        for name, value in zip(rest[::2], rest[1::2]):
            if name.endswith("-file"):
                contents[name[2:]] = Path(value).read_text("utf-8-sig")
            else:
                options[name[2:]] = value
        request = {
            "open": action, "options": options, "contents": contents, "project": os.getcwd(), "thread": os.environ.get("CODEX_THREAD_ID", "")}
        try:
            guard.sendall(json.dumps(request).encode() + b"\n")
            with guard.makefile("rb") as lines:
                reply = json.loads(lines.readline())
        except (OSError, ValueError):
            reply = {"error": "no_answer_from_guard", "hint": "This account may not be on the guard's list."}
        print(json.dumps(reply, ensure_ascii=False))
        return 1 if "error" in reply else 0


def _send(guard: socket.socket) -> None:
    try:
        while data := os.read(sys.stdin.fileno(), 65536):
            guard.sendall(data)
        guard.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def _receive(guard: socket.socket) -> None:
    with guard.makefile("rb", buffering=0) as lines:
        shutil.copyfileobj(lines, sys.stdout.buffer.raw, 65536)


if __name__ == "__main__":
    raise SystemExit(main())

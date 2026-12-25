"""TEST ONLY: starts ERA's real server like erabridge/testera.py, with scripted models that give the two skills fitting names."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "erabridge"))
import testera  # noqa: E402

NAMES = {"Rename photos": ("Tidy photo names", "rename photos"), "": ("Count crates in photos", "count crates")}
_replace = testera.replace_models


def replace_models() -> None:
    _replace()
    from era.models import model_transport

    scripted = type(model_transport.create_transport())

    class Named(scripted):
        def complete(self, request, **options):
            reply, asked = super().complete(request, **options), json.dumps(request["messages"])
            title, goal = next(value for start, value in NAMES.items() if start in asked)
            message = reply["choices"][0]["message"]
            message["content"] = message["content"].replace("test dispatch", title).replace('"enrol"', f'"{goal}"')
            return reply

    model_transport.create_transport = lambda *a, **k: Named()


testera.replace_models = replace_models
if __name__ == "__main__":
    testera.main()

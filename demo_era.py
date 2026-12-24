"""An agent reports experience to a real ERA server. Another agent can use it only after humans approve it.

Set ERA_REPO and ERA_PYTHON first (see DESIGN.md), then run: python demo_era.py [bastion|solo|anarchy]
"""

import sys
import tempfile

from erabridge.testbed import Devnet, Era, Postgres, available

if not available():
    raise SystemExit("Set ERA_REPO and ERA_PYTHON, and install Postgres. See DESIGN.md.")


def show(step: str, era: Era) -> None:
    raw, safe = era.ask(era.reader), era.ask()
    served = len(raw.get("artifacts") or raw.get("advisories") or [])
    print(f"{step}\n  ERA serves:   {served} item(s)\n  Agent learns: {[s['body'] for s in safe['skills']] or 'nothing'}")


mode = sys.argv[1] if len(sys.argv) > 1 else "bastion"
with tempfile.TemporaryDirectory() as folder, Devnet(folder) as net:
    postgres = Postgres()
    try:
        era = Era(net, postgres, mode)
        try:
            artifact, _ = era.learn("Check the address on a parcel before dispatch.")
            show(f"1. ERA ({mode} mode) admitted an item. No human has seen it.", era)
            era.gate.sync()
            show("2. The gate encrypted it and proposed it on the contract.", era)
            content_hash = era.approve(artifact)
            era.gate.sync()
            show("3. Both reviewers passed it and both humans approved it.", era)
            net.withdraw("Suspend", content_hash, "human-1")
            show("4. One human suspended it. The gate has not reacted yet, but the agent already refuses.", era)
            era.gate.sync()
            show("5. The gate reacted, so ERA stopped serving it too.", era)
        finally:
            era.close()
    finally:
        postgres.close()

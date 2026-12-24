"""Agent A writes a skill. Agent B can use it only while the humans' approval stands.  Run: python demo.py"""

import tempfile

from keygate.client import SkillRefused
from keygate.devnet import Devnet
from keygate.package import Skill


def attempt(agent, location):
    try:
        print(f"  Agent B: learned '{agent.learn(location).title}'")
    except SkillRefused as error:
        print(f"  Agent B: refused ({error})")


with tempfile.TemporaryDirectory() as folder, Devnet(folder) as net:
    skill = Skill.create("skill", "Count frames", "Group photos by frame mark, then count each mark once.")
    location, b = net.author().publish(skill), net.agent("agent-b")
    print("1. Agent A stores the encrypted skill. Agent B has the file.")
    attempt(b, location)
    item = net.propose(skill.content_hash)
    print("2. The skill is proposed. A reviewer can open it, Agent B cannot.")
    print(f"  Reviewer: opened '{net.desk('reviewer-1').open(location, item).title}'")
    attempt(b, location)
    for name in ("reviewer-1", "reviewer-2"):
        net.review(item, name)
    net.confirm()
    print("3. Both reviewers pass it. No human has approved yet.")
    attempt(b, location)
    for name in ("human-1", "human-2"):
        net.decide(item, name)
    net.confirm()
    print("4. Both humans approve.")
    attempt(b, location)
    net.withdraw("Revoke", skill.content_hash, "human-1")
    net.withdraw("Revoke", skill.content_hash, "human-2")
    b.new_session()
    print("5. Both humans revoke. Agent B starts a new session.")
    attempt(b, location)

"""Suspend, revoke and lift through the review tool, against a real local chain and key service."""

import pytest

from keygate.client import SkillLoader, SkillRefused
from keygate.devnet import CRITERIA, MANDATORY, REQUIRED, SCOPE, Devnet
from reviewtool.core import ReviewTool, ToolError
from reviewtool.demo import add
from reviewtool.withdraw import Withdrawals
from tests.test_reviewtool import Person, plain


@pytest.fixture(scope="module")
def net(tmp_path_factory):
    with Devnet(tmp_path_factory.mktemp("net")) as devnet:
        yield devnet


@pytest.fixture(scope="module")
def tool(net):
    return ReviewTool(net.review_tool_config())


class Human(Person):
    def __init__(self, net, tool, name):
        super().__init__(net, tool, name)
        self.withdrawals = Withdrawals(tool)

    def view(self, skill):
        return self.withdrawals.view("team", "0x" + skill.content_hash.hex(), self.address)

    def actions(self, skill):
        return {a["action"]: a for a in self.view(skill)["actions"]}

    def prepare(self, skill, action, acknowledged=()):
        return self.withdrawals.prepare("team", "0x" + skill.content_hash.hex(), self.address, action, list(acknowledged))

    def act(self, skill, action, confirm=False):
        ids = [f["id"] for f in self.actions(skill)[action]["findings"]] if confirm else []
        prepared = self.prepare(skill, action, ids)
        return self.withdrawals.finish(prepared["ticket"], self.sign(prepared))


@pytest.fixture
def one(net, tool):
    return Human(net, tool, "human-1")


@pytest.fixture
def two(net, tool):
    return Human(net, tool, "human-2")


def approved(net, title):
    skill, item = add(net, title, f"How to do this: {title}.")
    net.decide(item, "human-1")
    net.decide(item, "human-2")
    net.confirm()
    return skill, item


def agent_gets(net, skill):
    net.confirm()
    location = net.store.find(SCOPE, skill.content_hash)[0]
    try:
        return net._client(SkillLoader, "agent-b").load(location).body == skill.body
    except SkillRefused:
        return False


def refused(match, action, *args):
    with pytest.raises(ToolError, match=match):
        action(*args)


def test_one_human_suspends_unread_but_must_read_before_lifting(net, one, two):
    skill, item = approved(net, "Suspend me")
    assert agent_gets(net, skill)
    assert set(one.actions(skill)) == {"suspend", "revoke"} and one.view(skill)["opened"] is None
    after = one.act(skill, "suspend")
    assert after["state"] == "suspended" and not agent_gets(net, skill)
    assert after["history"][-2:] == [{"what": "Voted to suspend", "by": one.address}, {"what": "Suspended", "by": None}]
    assert set(two.actions(skill)) == {"lift", "revoke"} and two.actions(skill)["lift"]["needsReading"]
    refused("read it before", two.prepare, skill, "lift")
    two.open(item)
    assert plain(two.view(skill)["opened"]["body"]["segments"]) == skill.body
    refused("read it before", one.prepare, skill, "lift")  # Reading counts only for the person who read.
    assert two.act(skill, "lift")["state"] == "in use" and agent_gets(net, skill)


def test_two_humans_revoke_and_only_the_last_must_confirm(net, tool, one, two):
    skill, item = approved(net, "Revoke me")
    assert one.actions(skill)["revoke"]["findings"] == []
    assert one.act(skill, "revoke")["state"] == "suspended" and not agent_gets(net, skill)
    assert "revoke" not in one.actions(skill)
    refused("not possible", one.prepare, skill, "revoke")
    assert [f["title"] for f in two.actions(skill)["revoke"]["findings"]] == ["This cannot be undone"]
    refused("not confirmed", two.prepare, skill, "revoke")
    refused("not confirmed", two.prepare, skill, "revoke", ["made-up"])
    after = two.act(skill, "revoke", confirm=True)
    assert after["state"] == "revoked" and after["actions"] == [] and "for good" in after["problem"]
    refused("for good", one.prepare, skill, "lift")
    refused("can no longer be decided|no key", one.open, item)
    assert net.registry.read(net.registry.snapshot().latest, "isRevoked", skill.content_hash)


def test_lifting_cancels_a_revocation_that_was_started(net, one, two):
    skill, item = approved(net, "Disputed")
    one.act(skill, "revoke")
    two.open(item)
    assert [f["title"] for f in two.actions(skill)["lift"]["findings"]] == ["Someone signed to revoke this skill"]
    refused("not confirmed", two.prepare, skill, "lift")
    two.act(skill, "lift", confirm=True)
    # Counting starts again: one signature is not the last one.
    assert two.actions(skill)["revoke"]["findings"] == [] and "revoke" in one.actions(skill)
    assert two.act(skill, "revoke")["state"] == "suspended"


def test_warning_seen_before_a_second_signature_does_not_count(net, one, two):
    """The page of the second human is out of date: it still says that one more signature is needed."""
    skill, _ = approved(net, "Out of date")
    assert two.actions(skill)["revoke"]["findings"] == []
    one.act(skill, "revoke")
    refused("not confirmed", two.prepare, skill, "revoke", [])


def test_only_mandatory_humans_and_only_known_skills(net, tool, one):
    skill, item = approved(net, "Roles")
    for name in ("reviewer-1", "adviser", "agent-b"):
        other = Human(net, tool, name)
        assert "Only a mandatory human" in other.view(skill)["problem"] and other.view(skill)["actions"] == []
        for action in ("suspend", "revoke", "lift"):
            refused("Only a mandatory human", other.prepare, skill, action)
    refused("no longer be decided", Human(net, tool, "reviewer-1").open, item)  # The key service, not only the tool, refuses.
    view, address = one.withdrawals.view, one.address
    for scope, content in (("other", "0x" + skill.content_hash.hex()), ("team", "0x" + "22" * 32), ("team", "zz"), (None, None), ("team", 5)):
        refused("never approved", view, scope, content, address)
    for action in ("lift", "__init__", None, [], "Suspend"):
        refused("not possible", one.prepare, skill, action)
    assert one.view(skill)["state"] == "in use"


def test_signature_must_match_the_prepared_action(net, one, two):
    skill, _ = approved(net, "Signatures")
    suspend, revoke = one.prepare(skill, "suspend"), one.prepare(skill, "revoke")
    refused("Another account signed", one.withdrawals.finish, suspend["ticket"], one.sign(revoke))
    refused("Another account signed", one.withdrawals.finish, revoke["ticket"], two.sign(revoke))
    refused("too long", one.withdrawals.finish, suspend["ticket"], one.sign(suspend))  # Used once.
    ticket = one.prepare(skill, "suspend")
    refused("too long", one.tool.finish_decision, ticket["ticket"], one.sign(ticket))
    assert one.view(skill)["state"] == "in use"


def test_list_puts_stopped_skills_first(net, tool, one):
    skill, item = approved(net, "Listed")
    entry = next(s for s in one.withdrawals.skills(one.address) if s["contentHash"] == "0x" + skill.content_hash.hex())
    assert (entry["state"], entry["title"], entry["revokeVotes"]) == ("in use", None, 0)
    one.open(item)
    one.act(skill, "revoke")
    listed = one.withdrawals.skills(one.address)
    entry = next(s for s in listed if s["contentHash"] == "0x" + skill.content_hash.hex())
    assert (entry["state"], plain(entry["title"]), entry["revokeVotes"]) == ("suspended", "Listed", 1)
    states = [s["state"] for s in listed]
    assert states == sorted(states, key=["suspended", "in use", "expired", "withdrawn", "revoked"].index)


def test_new_policy_changes_who_can_stop_and_restarts_the_count(tmp_path):
    with Devnet(tmp_path) as net:
        tool = ReviewTool(net.review_tool_config())
        one, two, new = (Human(net, tool, n) for n in ("human-1", "human-2", "adviser"))
        skill, item = approved(net, "Handover")
        other, _ = approved(net, "Withdrawn")
        one.act(skill, "revoke")
        seats = {"human-2": MANDATORY, "adviser": MANDATORY, "reviewer-1": REQUIRED}
        config = (1, 50, 3, 7 * 86400, 180 * 86400, CRITERIA)
        net.send(net.registry.contract.functions.setPolicy(SCOPE, [(net.people[n].address, t) for n, t in seats.items()], config))
        assert "Only a mandatory human" in one.view(skill)["problem"]
        refused("can no longer be decided", one.open, item)
        assert two.actions(skill)["revoke"]["findings"] == []  # The old signature does not count under the new policy.
        new.open(item)  # Had no decision seat when it was approved.
        assert new.act(skill, "lift")["state"] == "in use"
        new.act(skill, "revoke")
        assert two.act(skill, "revoke", confirm=True)["state"] == "revoked"
        # The owner withdraws the first policy.
        net.send(net.registry.contract.functions.distrustPolicy(1))
        assert two.view(other)["state"] == "withdrawn" and set(two.actions(other)) == {"revoke"}
        # A single human revokes alone, so the first signature already needs the confirmation.
        config = (0, 50, 3, 7 * 86400, 180 * 86400, CRITERIA)
        net.send(net.registry.contract.functions.setPolicy(SCOPE, [(two.address, MANDATORY), (net.people["reviewer-1"].address, REQUIRED)], config))
        refused("not confirmed", two.prepare, other, "revoke")
        assert two.act(other, "revoke", confirm=True)["state"] == "revoked"

// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {KnowledgeRegistry as KR} from "../src/KnowledgeRegistry.sol";

/// A smart account that accepts any signature, like a wallet that lets an agent sign.
contract PermissiveWallet {
    function isValidSignature(bytes32, bytes calldata) external pure returns (bytes4) {
        return 0x1626ba7e;
    }
}

contract KnowledgeRegistryTest is Test {
    struct Wallet_ { address addr; uint256 key; }

    bytes32 constant SCOPE = keccak256("team");
    bytes32 constant OTHER_SCOPE = keccak256("other-team");
    bytes32 constant HASH = keccak256("skill S21 v2");
    bytes32 constant CRITERIA = keccak256("0 correct, 1 safe, 2 in scope");
    bytes32 constant NOTE = keccak256("evidence");

    KR reg;
    address multisig = makeAddr("human-multisig");
    Wallet_ human = _w("human");
    Wallet_ human2 = _w("human-2");
    Wallet_ r1 = _w("required-1");
    Wallet_ r2 = _w("required-2");
    Wallet_ r3 = _w("required-3");
    Wallet_ opt = _w("optional");
    Wallet_ author = _w("author");
    uint256 policy;

    function _w(string memory n) internal returns (Wallet_ memory w) {
        (w.addr, w.key) = makeAddrAndKey(n);
    }

    function setUp() public {
        vm.warp(1_800_000_000);
        reg = new KR(multisig);
        policy = _setPolicy(SCOPE, _reviewers());
        _setPolicy(OTHER_SCOPE, _reviewers());
        vm.startPrank(multisig);
        reg.setAuthor(SCOPE, author.addr, true);
        reg.setAuthor(OTHER_SCOPE, author.addr, true);
        vm.stopPrank();
    }

    // ---------------------------------------------------------------- helpers

    function _reviewers() internal view returns (KR.Reviewer[] memory r) {
        r = new KR.Reviewer[](6);
        r[0] = KR.Reviewer(human.addr, KR.Tier.Mandatory);
        r[1] = KR.Reviewer(human2.addr, KR.Tier.Mandatory);
        r[2] = KR.Reviewer(r1.addr, KR.Tier.Required);
        r[3] = KR.Reviewer(r2.addr, KR.Tier.Required);
        r[4] = KR.Reviewer(r3.addr, KR.Tier.Required);
        r[5] = KR.Reviewer(opt.addr, KR.Tier.Optional);
    }

    function _config() internal pure returns (KR.Config memory) {
        return KR.Config(2, 3, 3, 7 days, 180 days, CRITERIA);
    }

    function _setPolicy(bytes32 scope, KR.Reviewer[] memory r) internal returns (uint256) {
        vm.prank(multisig);
        return reg.setPolicy(scope, r, _config());
    }

    function _sign(KR target, uint256 key, bytes32 structHash) internal view returns (bytes memory) {
        (, string memory name, string memory version, uint256 chain, address where,,) = target.eip712Domain();
        bytes32 domain = keccak256(abi.encode(
            keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
            keccak256(bytes(name)), keccak256(bytes(version)), chain, where));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, keccak256(abi.encodePacked(hex"1901", domain, structHash)));
        return abi.encodePacked(r, s, v);
    }

    function _proposeSig(bytes32 scope, bytes32 h, bytes32 parent, Wallet_ memory w) internal view returns (bytes memory) {
        return _sign(reg, w.key, keccak256(abi.encode(reg.PROPOSE_TYPEHASH(), scope, h, parent,
            reg.currentPolicy(scope), reg.nextAttempt(scope, h), block.timestamp)));
    }

    function _proposeIn(bytes32 scope, bytes32 h) internal returns (bytes32) {
        return reg.propose(scope, h, 0, author.addr, block.timestamp, _proposeSig(scope, h, 0, author));
    }

    function _propose() internal returns (bytes32) {
        return _proposeIn(SCOPE, HASH);
    }

    function _proposeFails(bytes32 scope, bytes32 h, Wallet_ memory w, bytes4 err) internal {
        bytes memory sig = _proposeSig(scope, h, 0, w);
        vm.expectRevert(err);
        reg.propose(scope, h, 0, w.addr, block.timestamp, sig);
    }

    function _pass() internal pure returns (KR.Review memory) {
        return KR.Review(7, 0, NOTE);
    }

    function _fail() internal pure returns (KR.Review memory) {
        return KR.Review(5, 2, NOTE);
    }

    function _reviewSig(bytes32 id, Wallet_ memory w, KR.Review memory r) internal view returns (bytes memory) {
        return _sign(reg, w.key, keccak256(abi.encode(
            reg.REVIEW_TYPEHASH(), id, r.passed, r.failed, r.commentHash, block.timestamp)));
    }

    function _review(bytes32 id, Wallet_ memory w, KR.Review memory r) internal {
        reg.review(id, w.addr, r, block.timestamp, _reviewSig(id, w, r));
    }

    function _reviewFails(bytes32 id, Wallet_ memory w, KR.Review memory r, bytes4 err) internal {
        bytes memory sig = _reviewSig(id, w, r);
        vm.expectRevert(err);
        reg.review(id, w.addr, r, block.timestamp, sig);
    }

    function _allPass(bytes32 id) internal {
        _review(id, r1, _pass());
        _review(id, r2, _pass());
        _review(id, r3, _pass());
    }

    function _digest(bytes32 id) internal view returns (bytes32) {
        return reg.getItem(id).reviewsDigest;
    }

    function _decideSig(bytes32 id, Wallet_ memory w, bool yes) internal view returns (bytes memory) {
        return _sign(reg, w.key, keccak256(abi.encode(reg.DECIDE_TYPEHASH(), id, yes, _digest(id), block.timestamp)));
    }

    function _decide(bytes32 id, Wallet_ memory w, bool yes) internal {
        reg.decide(id, w.addr, yes, _digest(id), block.timestamp, _decideSig(id, w, yes));
    }

    function _decideFails(bytes32 id, Wallet_ memory w, bytes4 err) internal {
        _decideFailsWith(id, w.addr, _decideSig(id, w, true), err);
    }

    function _decideFailsWith(bytes32 id, address who, bytes memory sig, bytes4 err) internal {
        bytes32 d = _digest(id);
        vm.expectRevert(err);
        reg.decide(id, who, true, d, block.timestamp, sig);
    }

    function _approveIn(bytes32 scope, bytes32 h) internal returns (bytes32 id) {
        id = _proposeIn(scope, h);
        _allPass(id);
        _decide(id, human, true);
        _decide(id, human2, true);
    }

    function _approve() internal returns (bytes32) {
        return _approveIn(SCOPE, HASH);
    }

    function _withdrawSig(bytes32 typehash, Wallet_ memory w) internal view returns (bytes memory) {
        return _sign(reg, w.key, keccak256(abi.encode(typehash, SCOPE, HASH, reg.currentPolicy(SCOPE),
            reg.suspensionRound(SCOPE, HASH), block.timestamp)));
    }

    function _suspend(Wallet_ memory w) internal {
        reg.suspend(SCOPE, HASH, w.addr, block.timestamp, _withdrawSig(reg.SUSPEND_TYPEHASH(), w));
    }

    function _suspendFails(Wallet_ memory w, bytes4 err) internal {
        bytes memory sig = _withdrawSig(reg.SUSPEND_TYPEHASH(), w);
        vm.expectRevert(err);
        reg.suspend(SCOPE, HASH, w.addr, block.timestamp, sig);
    }

    function _revoke(Wallet_ memory w) internal {
        reg.revoke(SCOPE, HASH, w.addr, block.timestamp, _withdrawSig(reg.REVOKE_TYPEHASH(), w));
    }

    function _revokeFails(Wallet_ memory w, bytes4 err) internal {
        bytes memory sig = _withdrawSig(reg.REVOKE_TYPEHASH(), w);
        vm.expectRevert(err);
        reg.revoke(SCOPE, HASH, w.addr, block.timestamp, sig);
    }

    function _lift(Wallet_ memory w) internal {
        reg.liftSuspension(SCOPE, HASH, w.addr, block.timestamp, _withdrawSig(reg.LIFT_TYPEHASH(), w));
    }

    function _liftFails(Wallet_ memory w, bytes4 err) internal {
        bytes memory sig = _withdrawSig(reg.LIFT_TYPEHASH(), w);
        vm.expectRevert(err);
        reg.liftSuspension(SCOPE, HASH, w.addr, block.timestamp, sig);
    }

    function _live() internal view returns (bool) {
        return reg.isApproved(SCOPE, HASH);
    }

    function _assertStatus(bytes32 id, KR.Status s) internal view {
        assertEq(uint8(reg.getItem(id).status), uint8(s));
    }

    // ---------------------------------------------------------------- review and decision

    function test_ApprovedOnlyAfterEveryReviewAndEveryHuman() public {
        bytes32 id = _propose();
        _review(id, r1, _pass());
        _review(id, r2, _pass());
        _decideFails(id, human, KR.ReviewsIncomplete.selector);
        _review(id, r3, _pass());
        _decide(id, human, true);
        assertFalse(_live());
        _decide(id, human2, true);
        assertTrue(_live());
    }

    function test_AllAgentsTogetherCannotApprove() public {
        bytes32 id = _propose();
        _allPass(id);
        _review(id, opt, _pass());
        _decideFails(id, r1, KR.NotMandatoryHuman.selector);
        _decideFails(id, opt, KR.NotMandatoryHuman.selector);
        _decideFails(id, author, KR.NotMandatoryHuman.selector);
        assertFalse(_live());
    }

    /// Review finding: a relayer could hold back a signed failure while humans approved on the other reviews.
    function test_WithheldFailureBlocksApproval() public {
        bytes32 id = _propose();
        _review(id, r1, _pass());
        _review(id, r2, _pass());
        bytes memory withheld = _reviewSig(id, r3, _fail());
        _decideFails(id, human, KR.ReviewsIncomplete.selector);
        reg.review(id, r3.addr, _fail(), block.timestamp, withheld);
        _assertStatus(id, KR.Status.Rejected);
        _decideFails(id, human, KR.NotPending.selector);
    }

    function test_OptionalFailureDoesNotBlockAndLateCommentsAreRecorded() public {
        bytes32 id = _approve();
        _review(id, opt, _fail());
        assertEq(reg.getItem(id).optionalReviews, 1);
        assertEq(reg.getReview(id, opt.addr).failed, 2);
        assertTrue(_live());
        _reviewFails(id, opt, _pass(), KR.AlreadyActed.selector);
    }

    function test_RemovedAdviserCannotCommentLate() public {
        bytes32 id = _approve();
        KR.Reviewer[] memory r = _reviewers();
        r[5].account = makeAddr("replacement");
        _setPolicy(SCOPE, r);
        _reviewFails(id, opt, _pass(), KR.NotReviewer.selector);
    }

    function test_ReviewMustMatchCriteriaAndCarryEvidence() public {
        bytes32 id = _propose();
        _reviewFails(id, r1, KR.Review(3, 0, NOTE), KR.InvalidReview.selector); // criterion 2 not assessed
        _reviewFails(id, r1, KR.Review(7, 1, NOTE), KR.InvalidReview.selector); // passes and fails criterion 0
        _reviewFails(id, r1, KR.Review(15, 0, NOTE), KR.InvalidReview.selector); // no criterion 3
        _reviewFails(id, r1, KR.Review(7, 0, 0), KR.InvalidReview.selector); // a pass needs evidence too
        _reviewFails(id, r1, KR.Review(5, 2, 0), KR.InvalidReview.selector);
        _reviewFails(id, human, _pass(), KR.NotReviewer.selector);
        _review(id, opt, KR.Review(0, 1, NOTE)); // an adviser may comment on part
    }

    function test_ApprovalMustNameTheReviewsOnRecord() public {
        bytes32 id = _propose();
        bytes memory early = _decideSig(id, human, true);
        _allPass(id);
        vm.expectRevert(KR.ReviewsChanged.selector);
        reg.decide(id, human.addr, true, 0, block.timestamp, early);
    }

    /// Any actions in any order: the outcome must match the rule stated in the contract.
    function testFuzz_OutcomeMatchesRule(uint8 acts, uint8 yes, uint256 seed) public {
        // Bias towards complete, passing runs, which are otherwise rare.
        if (seed % 3 == 0) (acts, yes) = (type(uint8).max, type(uint8).max);
        Wallet_[6] memory w = [human, human2, r1, r2, r3, opt];
        for (uint256 i = 5; i > 0; --i) {
            uint256 j = uint256(keccak256(abi.encode(seed, i))) % (i + 1);
            (w[i], w[j]) = (w[j], w[i]);
        }
        bytes32 id = _propose();
        uint256 required;
        uint256 humans;
        bool rejected;
        // Two passes, so that humans who came too early get another turn.
        for (uint256 k; k < 12; ++k) {
            uint256 i = k % 6;
            if (acts >> i & 1 == 0 || reg.hasActed(id, w[i].addr)) continue;
            bool ok = yes >> i & 1 == 1;
            KR.Tier tier = reg.tierOf(policy, w[i].addr);
            if (tier != KR.Tier.Mandatory) {
                _review(id, w[i], ok ? _pass() : _fail());
                if (tier == KR.Tier.Required) {
                    ++required;
                    if (!ok) rejected = true;
                }
            } else if (rejected) {
                _decideFails(id, w[i], KR.NotPending.selector);
            } else if (!ok) {
                _decide(id, w[i], false);
                rejected = true;
            } else if (required < 3) {
                _decideFails(id, w[i], KR.ReviewsIncomplete.selector);
            } else {
                _decide(id, w[i], true);
                ++humans;
            }
        }
        assertEq(_live(), humans == 2);
        assertEq(reg.isRejected(HASH), rejected);
        assertEq(reg.pendingCount(policy, author.addr), rejected || humans == 2 ? 0 : 1);
    }

    // ---------------------------------------------------------------- signatures

    /// Review finding: wallet code could approve in place of a human.
    function test_DelegatedHumanKeyMustStillSignItself() public {
        bytes32 id = _propose();
        _allPass(id);
        address wallet = address(new PermissiveWallet());
        vm.signAndAttachDelegation(wallet, human.key);
        reg.nextAttempt(SCOPE, HASH); // the delegation is applied with the next call
        assertEq(human.addr.code, abi.encodePacked(hex"ef0100", wallet));

        _decideFailsWith(id, human.addr, "junk", KR.InvalidSignature.selector);
        _decideFailsWith(id, human.addr, _decideSig(id, r1, true), KR.InvalidSignature.selector);
        _decide(id, human, true); // the key itself still works
        assertEq(reg.getItem(id).humanApprovals, 1);
    }

    function test_WalletCodeCannotSuspendLiftOrRevokeForAHuman() public {
        _approve();
        vm.etch(human.addr, address(new PermissiveWallet()).code);
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.suspend(SCOPE, HASH, human.addr, block.timestamp, "junk");
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.revoke(SCOPE, HASH, human.addr, block.timestamp, "junk");
        _suspend(human2);
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.liftSuspension(SCOPE, HASH, human.addr, block.timestamp, "junk");
    }

    function test_ContractCannotTakeAMandatorySeatButMayReview() public {
        KR.Reviewer[] memory r = _reviewers();
        address wallet = address(new PermissiveWallet());
        r[2].account = wallet;
        _setPolicy(SCOPE, r);
        reg.review(_propose(), wallet, _pass(), block.timestamp, "any");

        r = _reviewers();
        r[0].account = wallet;
        vm.prank(multisig);
        vm.expectRevert(abi.encodeWithSelector(KR.InvalidPolicy.selector, "mandatory human is a contract"));
        reg.setPolicy(SCOPE, r, _config());
    }

    function test_ForgedAlteredAndReplayedDecisionsFail() public {
        bytes32 id = _propose();
        _allPass(id);
        _decideFailsWith(id, human.addr, _decideSig(id, r1, true), KR.InvalidSignature.selector);
        _decideFailsWith(id, human.addr, _decideSig(id, human, false), KR.InvalidSignature.selector);
        bytes memory foreign = _sign(new KR(multisig), human.key,
            keccak256(abi.encode(reg.DECIDE_TYPEHASH(), id, true, _digest(id), block.timestamp)));
        _decideFailsWith(id, human.addr, foreign, KR.InvalidSignature.selector);

        bytes memory sig = _decideSig(id, human, true);
        _decide(id, human, true);
        _decideFailsWith(id, human.addr, sig, KR.AlreadyActed.selector);
        bytes32 id2 = _proposeIn(SCOPE, keccak256("other content"));
        _allPass(id2);
        assertEq(_digest(id2), _digest(id));
        _decideFailsWith(id2, human.addr, sig, KR.InvalidSignature.selector);
    }

    function test_ExpiredSignatureFails() public {
        bytes32 id = _propose();
        _allPass(id);
        uint256 t = block.timestamp;
        bytes32 d = _digest(id);
        bytes memory sig = _decideSig(id, human, true);
        vm.warp(t + 1);
        vm.expectRevert(KR.Expired.selector);
        reg.decide(id, human.addr, true, d, t, sig);
    }

    function test_AlteredReviewFails() public {
        bytes32 id = _propose();
        bytes memory sig = _reviewSig(id, r1, _fail());
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.review(id, r1.addr, _pass(), block.timestamp, sig);
    }

    // ---------------------------------------------------------------- authors and limits

    function test_AuthorRules() public {
        _proposeFails(SCOPE, HASH, _w("eve"), KR.NotAuthor.selector);
        vm.startPrank(multisig);
        reg.setAuthor(SCOPE, r1.addr, true);
        reg.setAuthor(SCOPE, human.addr, true);
        reg.setAuthor(SCOPE, opt.addr, true);
        vm.stopPrank();
        _proposeFails(SCOPE, HASH, r1, KR.AuthorBlocksPolicy.selector);
        _proposeFails(SCOPE, HASH, human, KR.AuthorBlocksPolicy.selector);
        bytes32 id = reg.propose(SCOPE, HASH, 0, opt.addr, block.timestamp, _proposeSig(SCOPE, HASH, 0, opt));
        _reviewFails(id, opt, _pass(), KR.AuthorCannotReview.selector);
    }

    function test_PendingLimitAndRelease() public {
        bytes32 id = _propose();
        _proposeIn(SCOPE, "b");
        _proposeIn(SCOPE, "c");
        _proposeFails(SCOPE, "d", author, KR.TooManyPending.selector);
        vm.expectRevert(KR.StillOpen.selector);
        reg.close(id);
        _decide(id, human, false);
        bytes32 d = _proposeIn(SCOPE, "d"); // the rejection freed a slot

        vm.warp(block.timestamp + 7 days + 1);
        _proposeFails(SCOPE, "e", author, KR.TooManyPending.selector);
        reg.close(d);
        _proposeIn(SCOPE, "e");
        vm.expectRevert(KR.NotPending.selector);
        reg.close(d);
    }

    function test_OverdueItemCannotBeApprovedButCanBeProposedAgain() public {
        bytes32 id = _propose();
        _allPass(id);
        vm.warp(block.timestamp + 7 days + 1);
        _decideFails(id, human, KR.Expired.selector);
        _proposeFails(SCOPE, HASH, author, KR.AlreadyProposed.selector);
        reg.close(id);
        bytes32 again = _approve();
        assertTrue(again != id && _live());
    }

    function test_ProposalSignatureCannotBeReusedForTheNextAttempt() public {
        bytes memory sig = _proposeSig(SCOPE, HASH, 0, author);
        bytes32 id = _propose();
        _decide(id, human, false);
        vm.prank(multisig);
        reg.orderSecondReview(HASH);
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.propose(SCOPE, HASH, 0, author.addr, block.timestamp, sig);
    }

    // ---------------------------------------------------------------- lasting rejection

    /// Review finding: a new policy or another scope wiped out earlier rejections.
    function test_RejectionSurvivesPolicyChangeAndOtherScopes() public {
        bytes32 elsewhere = _proposeIn(OTHER_SCOPE, HASH);
        _allPass(elsewhere);
        _decide(_propose(), human, false);
        _setPolicy(SCOPE, _reviewers());
        _proposeFails(SCOPE, HASH, author, KR.AlreadyRejected.selector);
        _decideFails(elsewhere, human, KR.AlreadyRejected.selector);
        reg.close(elsewhere);
        _proposeFails(OTHER_SCOPE, HASH, author, KR.AlreadyRejected.selector);
    }

    function test_SecondReviewStartsFromZeroAndKeepsTheFirst() public {
        bytes32 first = _propose();
        _review(first, r1, _fail());
        vm.prank(r1.addr);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, r1.addr));
        reg.orderSecondReview(HASH);
        vm.prank(multisig);
        reg.orderSecondReview(HASH);
        assertFalse(_live());
        bytes32 second = _propose();
        assertEq(reg.getItem(second).requiredReviews, 0);
        _allPass(second);
        _decide(second, human, true);
        _decide(second, human2, true);
        assertTrue(_live());
        assertEq(reg.getReview(first, r1.addr).failed, 2);
        _assertStatus(first, KR.Status.Rejected);
        vm.prank(multisig);
        vm.expectRevert(KR.NotRejected.selector);
        reg.orderSecondReview(HASH);
    }

    function test_ProposalFlagsWithdrawnParent() public {
        _decide(_propose(), human, false);
        bytes32 edited = keccak256("skill S21 v2.");
        bytes memory sig = _proposeSig(SCOPE, edited, HASH, author);
        bytes32 id = reg.itemId(SCOPE, edited, policy, 0);
        vm.expectEmit(address(reg));
        emit KR.Proposed(id, SCOPE, edited, HASH, true, policy, 0, author.addr);
        reg.propose(SCOPE, edited, HASH, author.addr, block.timestamp, sig);
    }

    // ---------------------------------------------------------------- expiry and distrust

    function test_ApprovalExpiresAndCanBeRenewedWithoutAGap() public {
        _approve();
        _proposeFails(SCOPE, HASH, author, KR.AlreadyApproved.selector);
        uint256 end = block.timestamp + 180 days;
        vm.warp(end - 10 days);
        _approve();
        vm.warp(end + 1);
        assertTrue(_live());
        vm.warp(end + 170 days);
        assertFalse(_live());
    }

    function test_DistrustedPolicyWithdrawsItsApprovals() public {
        _approve();
        bytes32 pending = _proposeIn(SCOPE, "pending");
        _allPass(pending);
        uint256 next = _setPolicy(SCOPE, _reviewers());
        assertTrue(_live()); // a policy change alone keeps approvals
        vm.prank(multisig);
        reg.distrustPolicy(policy);
        assertFalse(_live());
        _decideFails(pending, human, KR.StalePolicy.selector);
        _approve(); // possible again at once, under the new policy
        assertTrue(_live());
        vm.prank(multisig);
        reg.distrustPolicy(next);
        assertFalse(_live());
        _proposeFails(SCOPE, HASH, author, KR.StalePolicy.selector);
    }

    // ---------------------------------------------------------------- suspension and revocation

    function test_AgentsSuspendTogetherAndHumanLifts() public {
        _approve();
        bytes memory old = _withdrawSig(reg.SUSPEND_TYPEHASH(), r1);
        _suspend(r1);
        assertTrue(_live());
        _suspendFails(r1, KR.AlreadyActed.selector);
        _suspend(r2);
        assertFalse(_live());
        _liftFails(r1, KR.NotMandatoryHuman.selector);
        _lift(human);
        assertTrue(_live());
        vm.expectRevert(KR.InvalidSignature.selector);
        reg.suspend(SCOPE, HASH, r1.addr, block.timestamp, old);
        _suspend(r1); // counting starts again
        assertTrue(_live());
    }

    function test_OneHumanSuspendsAtOnce() public {
        _suspendFails(human, KR.NotApproved.selector);
        _approve();
        _suspendFails(opt, KR.NotReviewer.selector);
        _suspend(human);
        assertFalse(_live());
        _suspendFails(human2, KR.AlreadySuspended.selector);
    }

    function test_SuspensionByAgentsCanBeDisabled() public {
        _approve();
        KR.Config memory c = _config();
        c.suspendQuorum = 0;
        vm.prank(multisig);
        reg.setPolicy(SCOPE, _reviewers(), c);
        _suspendFails(r1, KR.SuspensionDisabled.selector);
        _suspend(human);
        assertFalse(_live());
    }

    /// Review finding: one stolen human key could destroy approved knowledge for good.
    function test_OneHumanStopsDeliveryButTwoRevoke() public {
        _approve();
        _revokeFails(r1, KR.NotMandatoryHuman.selector);
        _revoke(human);
        assertFalse(_live());
        assertFalse(reg.isRevoked(HASH));
        _revokeFails(human, KR.AlreadyActed.selector);
        _lift(human2); // the other human disagrees
        assertTrue(_live());
        _revoke(human);
        _revoke(human2);
        assertTrue(reg.isRevoked(HASH));
        _liftFails(human, KR.AlreadyRevoked.selector);
        _proposeFails(SCOPE, HASH, author, KR.AlreadyRevoked.selector);
    }

    /// Review finding: content revoked in one scope stayed approved in another.
    function test_RevocationAppliesInEveryScope() public {
        _approve();
        _approveIn(OTHER_SCOPE, HASH);
        _revoke(human);
        assertTrue(reg.isApproved(OTHER_SCOPE, HASH)); // one signature only reaches its own scope
        _revoke(human2);
        assertFalse(reg.isApproved(OTHER_SCOPE, HASH));
    }

    function test_OnlyHumanCanRevokeAlone() public {
        KR.Reviewer[] memory r = _reviewers();
        r[1].tier = KR.Tier.Optional;
        _setPolicy(SCOPE, r);
        _revoke(human);
        assertTrue(reg.isRevoked(HASH));
    }

    function test_OwnerRevokesPendingContent() public {
        bytes32 id = _propose();
        _allPass(id);
        vm.prank(multisig);
        reg.revokeByOwner(HASH);
        _decideFails(id, human, KR.AlreadyRevoked.selector);
        reg.close(id);
    }

    function test_RevokeVotesDoNotCarryAcrossPolicies() public {
        _approve();
        _revoke(human);
        _setPolicy(SCOPE, _reviewers());
        _revoke(human2);
        assertFalse(reg.isRevoked(HASH));
        assertFalse(_live());
    }

    // ---------------------------------------------------------------- administration

    function test_EditedContentAndOtherScopeAreNotApproved() public {
        _approve();
        assertFalse(reg.isApproved(SCOPE, keccak256("edited in the database")));
        assertFalse(reg.isApproved(OTHER_SCOPE, HASH));
    }

    function test_OnlyOwnerAdministers() public {
        bytes memory err = abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, human.addr);
        vm.startPrank(human.addr);
        vm.expectRevert(err);
        reg.setPolicy(SCOPE, _reviewers(), _config());
        vm.expectRevert(err);
        reg.setAuthor(SCOPE, r1.addr, true);
        vm.expectRevert(err);
        reg.distrustPolicy(policy);
        vm.expectRevert(err);
        reg.revokeByOwner(HASH);
        vm.stopPrank();
        vm.prank(multisig);
        vm.expectRevert(KR.RenounceDisabled.selector);
        reg.renounceOwnership();
    }

    function _policyFails(KR.Reviewer[] memory r, KR.Config memory c, string memory why) internal {
        vm.prank(multisig);
        vm.expectRevert(abi.encodeWithSelector(KR.InvalidPolicy.selector, why));
        reg.setPolicy(SCOPE, r, c);
    }

    function test_InvalidPoliciesFail() public {
        KR.Reviewer[] memory r = _reviewers();
        KR.Config memory c = _config();
        c.suspendQuorum = 4;
        _policyFails(r, c, "suspend quorum too high");
        c = _config();
        c.approvalPeriod = 0;
        _policyFails(r, c, "zero limit");
        c = _config();
        c.criteriaCount = 257;
        _policyFails(r, c, "bad criteria");
        c = _config();
        r[0].tier = r[1].tier = KR.Tier.Required;
        _policyFails(r, c, "no mandatory human");
        r = _reviewers();
        r[2].tier = r[3].tier = r[4].tier = KR.Tier.Optional;
        _policyFails(r, c, "no required reviewer");
        r = _reviewers();
        r[0].account = r[1].account;
        _policyFails(r, c, "duplicate reviewer");
    }
}

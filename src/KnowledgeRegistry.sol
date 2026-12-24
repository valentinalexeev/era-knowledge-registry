// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import {ECDSA} from "@openzeppelin/contracts/utils/cryptography/ECDSA.sol";
import {EIP712} from "@openzeppelin/contracts/utils/cryptography/EIP712.sol";
import {SignatureChecker} from "@openzeppelin/contracts/utils/cryptography/SignatureChecker.sol";
import {Ownable, Ownable2Step} from "@openzeppelin/contracts/access/Ownable2Step.sol";

/// @title Approval registry for knowledge shared between agents
/// @notice Stores hashes and decisions only, never content. The owner should be a human-only multisig.
///
/// This contract is the source of truth for permission to use an item. Two stages lead to it:
///  1. Review.   Agents assess the item against the policy's quality criteria and attach comments.
///  2. Decision. Humans, and only humans, approve or reject it.
///
/// Tiers:
///  - Mandatory: a human decision key. Every one must approve. One rejection is enough to reject.
///               Only a signature by the key itself counts. Wallet code is never asked.
///  - Required:  a reviewer. Every one must assess every criterion before a human can approve, so a withheld
///               review blocks approval. One failed criterion rejects the item, and no human can override it.
///  - Optional:  an adviser. May comment on any criteria at any time. Never waited for and never blocks.
///
/// Lifetime of a decision:
///  - Approvals expire after the policy's `approvalPeriod` and can be renewed through a new review.
///  - Rejections and revocations apply to the content in every scope and survive policy changes.
///  - The owner can order a second review of rejected content. It starts from zero and the first stays on record.
///
/// Withdrawal:
///  - Suspend: any one mandatory human, or `suspendQuorum` required reviewers. A mandatory human can lift it.
///  - Revoke:  permanent. Two mandatory humans, or the only one if the policy has one. The first signature
///             already suspends the item. The owner can also revoke.
///  - Distrust a policy: the owner withdraws everything approved under it, e.g. after a key was compromised.
///
/// A `scope` identifies a namespace and, if wanted, a risk class. Readers must derive it themselves.
contract KnowledgeRegistry is EIP712, Ownable2Step {
    enum Tier { None, Optional, Required, Mandatory }
    enum Status { None, Pending, Approved, Rejected, Closed }

    /// @dev The owner must give Mandatory seats only to keys held by people, on devices no agent can use.
    ///      The chain cannot tell who holds a key.
    struct Reviewer {
        address account;
        Tier tier;
    }

    struct Config {
        uint16 suspendQuorum; // Required reviewers needed to suspend. 0 leaves suspension to humans.
        uint16 maxPendingPerAuthor;
        uint16 criteriaCount;
        uint32 reviewPeriod; // Seconds a proposal stays open.
        uint32 approvalPeriod; // Seconds an approval lasts.
        bytes32 criteriaHash; // Hash of the document that defines criterion 0, 1, 2...
    }

    struct Policy {
        uint16 mandatoryCount;
        uint16 requiredCount;
        bool distrusted;
        Config config;
    }

    struct Review {
        uint256 passed; // Bit i is set when criterion i passes.
        uint256 failed; // Bit i is set when criterion i fails.
        bytes32 commentHash; // Hash of the written evidence, stored off-chain. Needed for passes and failures.
    }

    struct Item {
        bytes32 scope;
        bytes32 contentHash;
        bytes32 parentHash; // Earlier content this was derived from, as declared by the author. May be 0.
        uint256 policyId;
        address author;
        uint64 closesAt;
        Status status;
        uint16 humanApprovals;
        uint16 requiredReviews;
        uint16 optionalReviews;
        bytes32 reviewsDigest; // Chained over the required reviews.
    }

    struct Approval {
        uint64 validUntil;
        uint256 policyId;
    }

    uint256 public constant MAX_REVIEWERS = 32;
    uint256 public constant RENEWAL_WINDOW = 14 days;

    bytes32 public constant PROPOSE_TYPEHASH = keccak256(
        "Propose(bytes32 scope,bytes32 contentHash,bytes32 parentHash,uint256 policyId,uint256 attempt,uint256 deadline)"
    );
    bytes32 public constant REVIEW_TYPEHASH = keccak256(
        "Review(bytes32 itemId,uint256 passed,uint256 failed,bytes32 commentHash,uint256 deadline)"
    );
    bytes32 public constant DECIDE_TYPEHASH =
        keccak256("Decide(bytes32 itemId,bool approve,bytes32 reviewsDigest,uint256 deadline)");
    bytes32 public constant SUSPEND_TYPEHASH =
        keccak256("Suspend(bytes32 scope,bytes32 contentHash,uint256 policyId,uint256 round,uint256 deadline)");
    bytes32 public constant REVOKE_TYPEHASH =
        keccak256("Revoke(bytes32 scope,bytes32 contentHash,uint256 policyId,uint256 round,uint256 deadline)");
    bytes32 public constant LIFT_TYPEHASH =
        keccak256("Lift(bytes32 scope,bytes32 contentHash,uint256 policyId,uint256 round,uint256 deadline)");

    uint256 public policyCount;
    mapping(uint256 policyId => Policy) private _policies;
    mapping(uint256 policyId => mapping(address account => Tier)) public tierOf;
    mapping(bytes32 scope => uint256 policyId) public currentPolicy;
    mapping(bytes32 scope => mapping(address account => bool)) public isAuthor;
    mapping(uint256 policyId => mapping(address author => uint256)) public pendingCount;

    mapping(bytes32 itemId => Item) private _items;
    mapping(bytes32 itemId => mapping(address account => bool)) public hasActed;
    mapping(bytes32 itemId => mapping(address account => Review)) private _reviews;
    mapping(bytes32 scope => mapping(bytes32 contentHash => mapping(uint256 policyId => uint256))) private _attempt;

    mapping(bytes32 scope => mapping(bytes32 contentHash => Approval)) public approvals;
    mapping(bytes32 contentHash => bool) public isRejected;
    mapping(bytes32 contentHash => bool) public isRevoked;
    mapping(bytes32 scope => mapping(bytes32 contentHash => bool)) public isSuspended;
    /// @notice Goes up each time a suspension is lifted, so that earlier signatures cannot be reused.
    mapping(bytes32 scope => mapping(bytes32 contentHash => uint256)) public suspensionRound;
    mapping(bytes32 ballot => uint256) private _votes;
    mapping(bytes32 ballot => mapping(address account => bool)) private _hasVoted;

    event PolicySet(bytes32 indexed scope, uint256 indexed policyId, Policy policy, Reviewer[] reviewers);
    event PolicyDistrusted(uint256 indexed policyId);
    event AuthorSet(bytes32 indexed scope, address indexed author, bool allowed);
    /// @param parentWithdrawn The declared parent was rejected or revoked. Reviewers should compare the two.
    event Proposed(
        bytes32 indexed itemId,
        bytes32 indexed scope,
        bytes32 indexed contentHash,
        bytes32 parentHash,
        bool parentWithdrawn,
        uint256 policyId,
        uint256 attempt,
        address author
    );
    event Reviewed(bytes32 indexed itemId, address indexed reviewer, Tier tier, Review review);
    event Decided(bytes32 indexed itemId, address indexed human, bool approve, bytes32 reviewsDigest);
    event Approved(bytes32 indexed itemId, bytes32 indexed scope, bytes32 indexed contentHash, uint256 validUntil);
    event Rejected(bytes32 indexed itemId, bytes32 indexed scope, bytes32 indexed contentHash);
    event Closed(bytes32 indexed itemId);
    event SecondReviewOrdered(bytes32 indexed contentHash);
    event SuspendVoted(bytes32 indexed scope, bytes32 indexed contentHash, address indexed by);
    event Suspended(bytes32 indexed scope, bytes32 indexed contentHash);
    event SuspensionLifted(bytes32 indexed scope, bytes32 indexed contentHash, address indexed by);
    event RevokeVoted(bytes32 indexed scope, bytes32 indexed contentHash, address indexed by);
    event Revoked(bytes32 indexed contentHash);

    error InvalidPolicy(string reason);
    error InvalidSignature();
    error Expired();
    error NotAuthor();
    error NotReviewer();
    error NotMandatoryHuman();
    error AuthorCannotReview();
    error AuthorBlocksPolicy();
    error TooManyPending();
    error AlreadyActed();
    error AlreadyProposed();
    error AlreadyApproved();
    error AlreadyRejected();
    error AlreadyRevoked();
    error AlreadySuspended();
    error NotPending();
    error NotApproved();
    error NotRejected();
    error NotSuspended();
    error StillOpen();
    error StalePolicy();
    error ReviewsIncomplete();
    error ReviewsChanged();
    error InvalidReview();
    error SuspensionDisabled();
    error RenounceDisabled();

    constructor(address humanMultisig) EIP712("KnowledgeRegistry", "1") Ownable(humanMultisig) {}

    // ---------------------------------------------------------------- owner

    /// @notice Install an immutable policy as the current one for `scope`.
    /// @dev Pending items under the previous policy become stale and must be proposed again. Existing approvals
    ///      stand. Use distrustPolicy as well if a key of the previous policy was compromised.
    function setPolicy(bytes32 scope, Reviewer[] calldata reviewers, Config calldata config)
        external
        onlyOwner
        returns (uint256 policyId)
    {
        if (reviewers.length > MAX_REVIEWERS) revert InvalidPolicy("too many reviewers");
        if (config.criteriaCount == 0 || config.criteriaCount > 256 || config.criteriaHash == 0) {
            revert InvalidPolicy("bad criteria");
        }
        if (config.maxPendingPerAuthor == 0 || config.reviewPeriod == 0 || config.approvalPeriod == 0) {
            revert InvalidPolicy("zero limit");
        }
        policyId = ++policyCount;
        Policy memory p;
        p.config = config;
        for (uint256 i; i < reviewers.length; ++i) {
            Reviewer calldata r = reviewers[i];
            if (r.account == address(0) || r.tier == Tier.None) revert InvalidPolicy("empty reviewer");
            if (tierOf[policyId][r.account] != Tier.None) revert InvalidPolicy("duplicate reviewer");
            tierOf[policyId][r.account] = r.tier;
            if (r.tier == Tier.Mandatory) {
                // A contract has no key of its own and could never sign.
                if (_isContract(r.account)) revert InvalidPolicy("mandatory human is a contract");
                ++p.mandatoryCount;
            } else if (r.tier == Tier.Required) {
                ++p.requiredCount;
            }
        }
        if (p.mandatoryCount == 0) revert InvalidPolicy("no mandatory human");
        if (p.requiredCount == 0) revert InvalidPolicy("no required reviewer");
        if (config.suspendQuorum > p.requiredCount) revert InvalidPolicy("suspend quorum too high");
        _policies[policyId] = p;
        currentPolicy[scope] = policyId;
        emit PolicySet(scope, policyId, p, reviewers);
    }

    /// @notice Withdraw every approval given under a policy and stop its pending items. Cannot be undone, but
    ///         the content can be proposed again under a new policy.
    function distrustPolicy(uint256 policyId) external onlyOwner {
        if (policyId == 0 || policyId > policyCount) revert InvalidPolicy("unknown policy");
        _policies[policyId].distrusted = true;
        emit PolicyDistrusted(policyId);
    }

    function setAuthor(bytes32 scope, address author, bool allowed) external onlyOwner {
        isAuthor[scope][author] = allowed;
        emit AuthorSet(scope, author, allowed);
    }

    /// @notice Let rejected content be proposed again, e.g. after a faulty review. This approves nothing: every
    ///         required reviewer and every mandatory human must act again. The first review stays on record.
    function orderSecondReview(bytes32 contentHash) external onlyOwner {
        if (!isRejected[contentHash]) revert NotRejected();
        isRejected[contentHash] = false;
        emit SecondReviewOrdered(contentHash);
    }

    function revokeByOwner(bytes32 contentHash) external onlyOwner {
        _revoke(contentHash);
    }

    /// @dev Losing the owner would freeze the reviewer list forever.
    function renounceOwnership() public pure override {
        revert RenounceDisabled();
    }

    // ---------------------------------------------------------------- proposal

    /// @notice Submit an author's signed proposal for the scope's current policy. Anyone may relay it.
    /// @dev The author signs the attempt number given by nextAttempt.
    function propose(
        bytes32 scope,
        bytes32 contentHash,
        bytes32 parentHash,
        address author,
        uint256 deadline,
        bytes calldata signature
    ) external returns (bytes32 id) {
        uint256 policyId = _checkProposable(scope, contentHash, author);
        uint256 attempt = nextAttempt(scope, contentHash);
        id = itemId(scope, contentHash, policyId, attempt);
        if (_items[id].status != Status.None) revert AlreadyProposed();
        bytes32 structHash =
            keccak256(abi.encode(PROPOSE_TYPEHASH, scope, contentHash, parentHash, policyId, attempt, deadline));
        _verify(author, structHash, deadline, signature);

        _open(Item({
            scope: scope,
            contentHash: contentHash,
            parentHash: parentHash,
            policyId: policyId,
            author: author,
            closesAt: uint64(block.timestamp + _policies[policyId].config.reviewPeriod),
            status: Status.Pending,
            humanApprovals: 0,
            requiredReviews: 0,
            optionalReviews: 0,
            reviewsDigest: 0
        }), id, attempt);
    }

    /// @notice Close a pending item that can no longer be approved and free its author's slot. Anyone may call it.
    function close(bytes32 id) external {
        Item storage item = _items[id];
        if (item.status != Status.Pending) revert NotPending();
        if (
            block.timestamp <= item.closesAt && !isRevoked[item.contentHash] && !isRejected[item.contentHash]
                && _isCurrent(item)
        ) revert StillOpen();
        _finish(item, Status.Closed);
        emit Closed(id);
    }

    // ---------------------------------------------------------------- review and decision

    /// @notice Record a reviewer's signed assessment. Reviews are final. Anyone may relay them.
    /// @dev No review can approve an item. Optional reviews stay open after the decision, without changing it, as
    ///      long as the reviewer still has a seat in the scope's current policy.
    function review(bytes32 id, address reviewer, Review calldata r, uint256 deadline, bytes calldata signature)
        external
    {
        Item storage item = _items[id];
        if (item.status == Status.None) revert NotPending();
        Tier tier = tierOf[item.policyId][reviewer];
        if (tier != Tier.Required && tier != Tier.Optional) revert NotReviewer();
        if (tierOf[currentPolicy[item.scope]][reviewer] == Tier.None) revert NotReviewer();
        if (reviewer == item.author) revert AuthorCannotReview();
        if (hasActed[id][reviewer]) revert AlreadyActed();

        uint256 all = type(uint256).max >> (256 - _policies[item.policyId].config.criteriaCount);
        uint256 assessed = r.passed | r.failed;
        if (r.passed & r.failed != 0 || assessed & ~all != 0 || r.commentHash == 0) revert InvalidReview();
        if (tier == Tier.Required && assessed != all) revert InvalidReview();
        _verify(
            reviewer,
            keccak256(abi.encode(REVIEW_TYPEHASH, id, r.passed, r.failed, r.commentHash, deadline)),
            deadline,
            signature
        );

        hasActed[id][reviewer] = true;
        _reviews[id][reviewer] = r;
        emit Reviewed(id, reviewer, tier, r);
        if (tier == Tier.Optional) {
            ++item.optionalReviews;
            return;
        }
        ++item.requiredReviews;
        if (item.status == Status.Pending) {
            item.reviewsDigest =
                keccak256(abi.encode(item.reviewsDigest, reviewer, r.passed, r.failed, r.commentHash));
            if (r.failed != 0) _reject(id, item);
        }
    }

    /// @notice Submit a mandatory human's signed decision. This is the only way to approve an item.
    /// @param reviewsDigest The item's digest when the human signed. An approval must match the complete set of
    ///        required reviews. A rejection is accepted before the reviews are complete.
    function decide(
        bytes32 id,
        address human,
        bool approve,
        bytes32 reviewsDigest,
        uint256 deadline,
        bytes calldata signature
    ) external {
        Item storage item = _items[id];
        if (item.status != Status.Pending) revert NotPending();
        if (isRevoked[item.contentHash]) revert AlreadyRevoked();
        if (!_isCurrent(item)) revert StalePolicy();
        if (tierOf[item.policyId][human] != Tier.Mandatory) revert NotMandatoryHuman();
        if (hasActed[id][human]) revert AlreadyActed();
        Policy memory p = _policies[item.policyId];
        if (approve) {
            if (block.timestamp > item.closesAt) revert Expired();
            if (isRejected[item.contentHash]) revert AlreadyRejected();
            if (item.requiredReviews != p.requiredCount) revert ReviewsIncomplete();
            if (reviewsDigest != item.reviewsDigest) revert ReviewsChanged();
        }
        _verifyDirect(
            human, keccak256(abi.encode(DECIDE_TYPEHASH, id, approve, reviewsDigest, deadline)), deadline, signature
        );

        hasActed[id][human] = true;
        emit Decided(id, human, approve, reviewsDigest);
        if (!approve) {
            _reject(id, item);
        } else if (++item.humanApprovals == p.mandatoryCount) {
            _finish(item, Status.Approved);
            uint64 validUntil = uint64(block.timestamp + p.config.approvalPeriod);
            approvals[item.scope][item.contentHash] = Approval(validUntil, item.policyId);
            emit Approved(id, item.scope, item.contentHash, validUntil);
        }
    }

    // ---------------------------------------------------------------- withdrawal

    /// @notice Stop delivery in a scope. One mandatory human is enough. Required reviewers need `suspendQuorum`.
    function suspend(bytes32 scope, bytes32 contentHash, address by, uint256 deadline, bytes calldata signature)
        external
    {
        if (isRevoked[contentHash]) revert AlreadyRevoked();
        if (approvals[scope][contentHash].validUntil <= block.timestamp) revert NotApproved();
        if (isSuspended[scope][contentHash]) revert AlreadySuspended();
        uint256 policyId = currentPolicy[scope];
        Tier tier = tierOf[policyId][by];
        if (tier != Tier.Mandatory && tier != Tier.Required) revert NotReviewer();
        uint256 needed = tier == Tier.Mandatory ? 1 : _policies[policyId].config.suspendQuorum;
        if (needed == 0) revert SuspensionDisabled();

        (bytes32 ballot, bytes32 structHash) = _ballot(SUSPEND_TYPEHASH, scope, contentHash, policyId, deadline);
        if (_hasVoted[ballot][by]) revert AlreadyActed();
        if (tier == Tier.Mandatory) _verifyDirect(by, structHash, deadline, signature);
        else _verify(by, structHash, deadline, signature);

        _hasVoted[ballot][by] = true;
        emit SuspendVoted(scope, contentHash, by);
        if (++_votes[ballot] >= needed) _suspend(scope, contentHash);
    }

    /// @notice Resume delivery on the signature of one mandatory human. Clears suspend and revoke votes.
    function liftSuspension(bytes32 scope, bytes32 contentHash, address human, uint256 deadline, bytes calldata signature)
        external
    {
        if (isRevoked[contentHash]) revert AlreadyRevoked();
        if (!isSuspended[scope][contentHash]) revert NotSuspended();
        uint256 policyId = currentPolicy[scope];
        if (tierOf[policyId][human] != Tier.Mandatory) revert NotMandatoryHuman();
        (, bytes32 structHash) = _ballot(LIFT_TYPEHASH, scope, contentHash, policyId, deadline);
        _verifyDirect(human, structHash, deadline, signature);
        isSuspended[scope][contentHash] = false;
        ++suspensionRound[scope][contentHash];
        emit SuspensionLifted(scope, contentHash, human);
    }

    /// @notice Vote to withdraw content permanently, in every scope. The first vote suspends it in this scope.
    ///         It takes two mandatory humans, or the only one. Content that was never proposed can be blocked too.
    function revoke(bytes32 scope, bytes32 contentHash, address human, uint256 deadline, bytes calldata signature)
        external
    {
        if (isRevoked[contentHash]) revert AlreadyRevoked();
        uint256 policyId = currentPolicy[scope];
        if (tierOf[policyId][human] != Tier.Mandatory) revert NotMandatoryHuman();
        (bytes32 ballot, bytes32 structHash) = _ballot(REVOKE_TYPEHASH, scope, contentHash, policyId, deadline);
        if (_hasVoted[ballot][human]) revert AlreadyActed();
        _verifyDirect(human, structHash, deadline, signature);

        _hasVoted[ballot][human] = true;
        emit RevokeVoted(scope, contentHash, human);
        if (!isSuspended[scope][contentHash]) _suspend(scope, contentHash);
        if (++_votes[ballot] >= 2 || _policies[policyId].mandatoryCount == 1) _revoke(contentHash);
    }

    // ---------------------------------------------------------------- views

    /// @notice The check a receiving agent makes on a hash and scope that it computed itself.
    function isApproved(bytes32 scope, bytes32 contentHash) external view returns (bool) {
        Approval memory a = approvals[scope][contentHash];
        return a.validUntil > block.timestamp && !_policies[a.policyId].distrusted && !isRevoked[contentHash]
            && !isSuspended[scope][contentHash];
    }

    function getPolicy(uint256 policyId) external view returns (Policy memory) {
        return _policies[policyId];
    }

    function getItem(bytes32 id) external view returns (Item memory) {
        return _items[id];
    }

    function getReview(bytes32 id, address reviewer) external view returns (Review memory) {
        return _reviews[id][reviewer];
    }

    /// @notice The attempt number an author must sign. It moves on once the previous attempt is finished.
    function nextAttempt(bytes32 scope, bytes32 contentHash) public view returns (uint256 attempt) {
        uint256 policyId = currentPolicy[scope];
        attempt = _attempt[scope][contentHash][policyId];
        Status status = _items[itemId(scope, contentHash, policyId, attempt)].status;
        if (status != Status.None && status != Status.Pending) ++attempt;
    }

    function itemId(bytes32 scope, bytes32 contentHash, uint256 policyId, uint256 attempt)
        public
        pure
        returns (bytes32)
    {
        return keccak256(abi.encode(scope, contentHash, policyId, attempt));
    }

    // ---------------------------------------------------------------- internals

    function _open(Item memory item, bytes32 id, uint256 attempt) private {
        _items[id] = item;
        _attempt[item.scope][item.contentHash][item.policyId] = attempt;
        ++pendingCount[item.policyId][item.author];
        bool parentWithdrawn = isRejected[item.parentHash] || isRevoked[item.parentHash];
        emit Proposed(
            id, item.scope, item.contentHash, item.parentHash, parentWithdrawn, item.policyId, attempt, item.author
        );
    }

    function _checkProposable(bytes32 scope, bytes32 contentHash, address author)
        private
        view
        returns (uint256 policyId)
    {
        policyId = currentPolicy[scope];
        Policy memory p = _policies[policyId];
        if (policyId == 0 || p.distrusted) revert StalePolicy();
        if (!isAuthor[scope][author]) revert NotAuthor();
        if (isRevoked[contentHash]) revert AlreadyRevoked();
        if (isRejected[contentHash]) revert AlreadyRejected();
        Approval memory a = approvals[scope][contentHash];
        if (!_policies[a.policyId].distrusted && a.validUntil > block.timestamp + RENEWAL_WINDOW) {
            revert AlreadyApproved();
        }
        // An author may not review or decide, and every seat in these tiers must act.
        Tier tier = tierOf[policyId][author];
        if (tier == Tier.Mandatory || tier == Tier.Required) revert AuthorBlocksPolicy();
        if (pendingCount[policyId][author] >= p.config.maxPendingPerAuthor) revert TooManyPending();
    }

    function _isCurrent(Item storage item) private view returns (bool) {
        return item.policyId == currentPolicy[item.scope] && !_policies[item.policyId].distrusted;
    }

    function _finish(Item storage item, Status status) private {
        item.status = status;
        --pendingCount[item.policyId][item.author];
    }

    function _reject(bytes32 id, Item storage item) private {
        _finish(item, Status.Rejected);
        isRejected[item.contentHash] = true;
        emit Rejected(id, item.scope, item.contentHash);
    }

    function _suspend(bytes32 scope, bytes32 contentHash) private {
        isSuspended[scope][contentHash] = true;
        emit Suspended(scope, contentHash);
    }

    function _revoke(bytes32 contentHash) private {
        if (isRevoked[contentHash]) revert AlreadyRevoked();
        isRevoked[contentHash] = true;
        emit Revoked(contentHash);
    }

    function _ballot(bytes32 typehash, bytes32 scope, bytes32 contentHash, uint256 policyId, uint256 deadline)
        private
        view
        returns (bytes32 ballot, bytes32 structHash)
    {
        uint256 round = suspensionRound[scope][contentHash];
        ballot = keccak256(abi.encode(typehash, scope, contentHash, policyId, round));
        structHash = keccak256(abi.encode(typehash, scope, contentHash, policyId, round, deadline));
    }

    /// @dev For agents. Accepts ordinary keys and ERC-1271 smart accounts.
    function _verify(address signer, bytes32 structHash, uint256 deadline, bytes calldata signature) private view {
        if (block.timestamp > deadline) revert Expired();
        if (!SignatureChecker.isValidSignatureNow(signer, _hashTypedDataV4(structHash), signature)) {
            revert InvalidSignature();
        }
    }

    /// @dev For mandatory humans. Only the key itself counts, even if the account has delegated to wallet code
    ///      under EIP-7702.
    function _verifyDirect(address human, bytes32 structHash, uint256 deadline, bytes calldata signature) private view {
        if (block.timestamp > deadline) revert Expired();
        (address signer, ECDSA.RecoverError err,) = ECDSA.tryRecover(_hashTypedDataV4(structHash), signature);
        if (err != ECDSA.RecoverError.NoError || signer != human) revert InvalidSignature();
    }

    /// @dev An EIP-7702 delegation (0xef0100 and an address) still has a key behind it.
    function _isContract(address account) private view returns (bool) {
        bytes memory code = account.code;
        if (code.length == 0) return false;
        return code.length != 23 || bytes3(code) != 0xef0100;
    }
}

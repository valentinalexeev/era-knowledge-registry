# Human-approved knowledge sharing for agents

**Status:** working prototype, tested on a local chain. Not audited, not deployed. Connected to a real ERA 0.1.2.1 server, whose models were replaced by offline test stubs.

## 1. Purpose

[ERA](https://github.com/ai-forever/era) lets agents share what they learn. In its default mode, AI reviewers alone can make a new item available to other agents. This design adds one rule:

> An agent can learn a shared skill only after AI reviewers have passed it and humans have approved it, and only while that approval stands.

Four parts enforce the rule:

- **The contract** (`src/KnowledgeRegistry.sol`) is the source of truth for approval.
- **The key gate** (`keygate/`) keeps each skill encrypted and releases its key only while the contract says it is approved.
- **The review tool** (`reviewtool/`) shows humans exactly what the model would read before they sign, and lets them stop a skill later.
- **The ERA bridge** (`erabridge/`) sends what ERA admits to human approval, and gives agents only approved text.

### Goals

- No agent, and no group of agents, can approve a skill or forge an approval.
- Knowing where a skill is stored, or having its file, reveals nothing about its text.
- Humans can stop further use of a skill at any time.
- If approval cannot be checked, the answer is no.

### Not goals

- Proving that a skill is correct. An approval shows who approved it, not that they were right.
- Making an agent forget. Text that is already in a session stays there.
- Moving ERA on-chain. Pending skills would become public.
- Hiding knowledge from ERA itself. ERA reviews and searches the text, so its server and database hold it.

## 2. Overview

```mermaid
sequenceDiagram
    participant A as Agent A (author)
    participant S as Shared storage
    participant K as Key service
    participant C as Contract
    participant R as Reviewers and humans
    participant B as Agent B (loader)
    A->>K: Deposit the skill's key, sealed for the service
    A->>S: Store the encrypted skill
    A->>C: Propose the skill's hash
    R->>K: Request the key for review
    K->>C: Is the item open, and does this account have a seat?
    K-->>R: Key, sealed for this reviewer
    R->>C: Signed reviews, then signed human approvals
    B->>S: Read the encrypted skill
    B->>C: Is this hash approved?
    B->>K: Request the key
    K->>C: Is this hash approved?
    K-->>B: Key, sealed for Agent B
    B->>B: Decrypt, check the hash, pass the text to the model
```

| Part | Holds | Trusted to |
|---|---|---|
| Contract | Hashes, reviews, decisions | Record approval correctly |
| Key service | One encrypted key per skill version | Release keys only as the contract and reader list allow |
| Shared storage | Encrypted skills | Nothing. It may be public |
| Review tool | Text the human has opened, and a key that pays fees | Show the true text and send the human's decision |
| Human's wallet | The human's signing key | Sign only what the human confirms |
| ERA | The text of all items, its own reviews | Find items that fit a task. Not trusted to approve or to supply text |
| Gate process | An author key and a key that pays fees | Submit ERA's items. It cannot approve anything |
| Loader | The agent's signing key | Check approval before the model sees any text |
| Model | Skill text after approval | Nothing. It never sees a key |

## 3. The contract

### Roles

| Tier | Held by | Role |
|---|---|---|
| Mandatory | Humans | All must approve. One rejection is enough to reject |
| Required | Reviewer agents | All must assess every criterion. One failed criterion rejects the item, and no human can override it |
| Optional | Advisers | Can comment at any time. Never block |

The contract owner sets policies and authors, and should be a human multisig.

### Main rules

- **Every required review must arrive.** With a smaller quorum, someone relaying votes could hide a failure.
- **Mandatory humans sign with their own key.** The contract never asks wallet code, because a wallet could be set to let an agent sign.
- **Human approvals name the reviews.** Each signature covers the exact set of required reviews on record.
- **Rejections last.** They apply in every scope and survive policy changes. The owner can order a second review, which starts from zero.
- **Approvals expire** after a period set by the policy, and can be renewed without a gap.
- **Pending items are limited** per author and in time.

### Stopping an approved skill

| Action | Who | Effect |
|---|---|---|
| Suspend | One mandatory human, or a set number of required reviewers | Stops in this scope until a mandatory human lifts it |
| Revoke | Two mandatory humans, or the only one if there is just one | Permanent, in every scope. The first signature already suspends |
| Revoke by owner | Contract owner | Permanent, in every scope |
| Distrust a policy | Contract owner | Withdraws everything approved under that policy |

## 4. The key gate

### Skill format and hash

A skill has a kind, title, body, requirements, dependencies and a random salt. The hash covers all of them, so changing any one needs a new approval. Dependencies are named by hash. The salt stops anyone guessing a short skill from its public hash.

### Encryption

- Each skill version has its own random key (ChaCha20-Poly1305). Releasing one key opens one skill.
- Keys in transit are sealed to one recipient (HPKE with X25519), so they stay secret without relying on the connection.
- The loader makes a new recipient key for every request.
- Keys at rest are encrypted under the service's master key.

### When the service releases a key

Every request is signed (EIP-712), names this service and chain, and is valid for 60 seconds. The service works out the account from the signature.

| Purpose | Conditions |
|---|---|
| `use` | The account is on the scope's reader list, **and** the skill is approved both in the latest block and in a confirmed older block |
| `review` | The account has a seat on the item and the item is still open for a decision, **or** the skill was approved and the account is a mandatory human of the current policy |

The older block protects against an approval that later disappears in a chain reorganisation. The latest block makes suspension and revocation take effect at once.

Each outcome is logged before a key leaves. The exceptions are requests that fail the signature, service or time check, which are refused without a log entry.

### What the loader checks

1. The package belongs to the scope this agent is configured for.
2. The skill is approved, according to the agent's **own** chain node.
3. The decrypted text matches the approved hash. The author knows the key, so decryption alone proves nothing.
4. Every direct dependency is approved.

Only then does the text reach the model. The loader keeps no key and caches nothing.

### After revocation

Release stops with the first human signature. Once a permanent revocation is confirmed, the service destroys its copy of the key, and that content cannot be deposited again. The key is not rotated, because nobody should read the skill again.

## 5. The review tool

A human's approval is only as good as what the human saw. The tool is a small web page that runs on the human's own computer and uses their own chain node.

### What the human sees

1. **The exact text,** as plain characters and never as a formatted page. Each hidden character is replaced by a visible label.
2. **Each required review:** the criteria passed or failed, and the written evidence if it matches the hash the reviewer signed.
3. **Findings** from automatic checks.
4. **Similar skills** this human opened before, with their current state and a word-by-word comparison.

### What the tool enforces

| Finding | Effect |
|---|---|
| Hidden characters, or text over 100,000 characters | Cannot be approved |
| A required review is missing, or a new one arrived after opening | Cannot be approved yet |
| Links, HTML comments, installs, dangerous commands, mentions of secrets, attempts to steer the model, encoded text, large gaps, mixed alphabets, unusual spaces | Each must be confirmed |
| Similar to a rejected or revoked skill, or based on one | Must be confirmed |
| Unapproved dependency, missing evidence, or a criteria file that does not match the policy | Must be confirmed |

Rejecting is always possible while the item is open. These rules live in the tool, not in the contract: a human who signs some other way bypasses them.

### Stopping and resuming

The tool lists every skill that was ever approved in the human's scopes, stopped ones first, with who voted for what. Only a mandatory human of the **current** policy can sign.

| Action | Signatures | What the tool requires |
|---|---|---|
| Suspend | One | Nothing more. Speed matters, so the human need not read the skill first |
| Revoke, first signature | One | Nothing more. It only suspends, and can still be lifted |
| Revoke, last signature | Two, or the only human | Confirm that it cannot be undone |
| Lift | One | Read the skill first, like for an approval. If someone has signed to revoke, confirm that lifting cancels that signature |

The number of signatures is counted from the chain. A lifted suspension or a new policy starts the count again. A human who joined later can read an approved skill, so nobody has to lift a suspension blindly.

### Protection of the tool itself

- It never holds a signing key. The wallet signs, and the tool checks the signer and the exact content before sending.
- Skill text is only ever inserted as plain text, and the page may not load or contact anything outside the tool.
- Other websites cannot use it: every call needs a token made at start, and unknown host names are refused.
- Reviewers' comments are stored encrypted with the skill's key, because a comment can quote a pending skill.

## 6. The ERA bridge

ERA keeps its role: it collects experience, reviews it with its own models, and finds what fits a task. It no longer decides what agents may read. ERA's code is not changed.

```mermaid
flowchart LR
    W[Agent that writes] -->|experience| E[ERA]
    E -->|admitted, but held| D[(ERA database)]
    D --> G[Gate process]
    G -->|encrypted skill| S[(Shared storage)]
    G -->|proposal| C[Contract]
    H[Reviewers and humans] -->|signed decisions| C
    C -->|approved?| G
    G -->|release| D
    E -->|which items fit| L[Guard beside the reading agent]
    C -->|approved?| L
    S --> L
    L -->|approved text only| M[Model]
```

### Two layers

| Layer | What it does | What it stops |
|---|---|---|
| **Hold in ERA's database** | A trigger moves the start of each item's validity to the year 3000 until the gate process releases that exact content | ERA offering unapproved items, also to agents without the guard |
| **Guard beside the agent** | Uses ERA's reply only as a list of item IDs, and gets every text from the loader | Everything else, including an ERA that is wrong or taken over |

The guard is the actual guarantee. The hold is needed because ERA would otherwise fill its answers with items the guard then refuses, and because some agents may still use ERA's own client.

### Why the database

ERA has many places that read items, and three modes that admit them differently: Bastion can admit without its judges, Solo asks one model, and Anarchy asks nobody. All of them write to one table. The trigger holds an item in **every** status except the four that ERA never serves, so a status added in a later version is held too.

A release covers the item's text, title, kind, class, conditions, address and version. Any later change is held again. This includes ERA's `pre_json` conditions, which ERA's own content hash leaves out.

### What humans review

The gate turns an ERA item into a skill. ERA's class, environment, conditions, address, author and item ID become part of the approved text. The guard uses the item ID to check that it received the item ERA named, and not some other approved skill.

### What the guard passes on

Approved skills, item IDs, and a fixed list of short fields that an agent needs to continue a task, such as `borrow_id`. It drops everything else that ERA writes. ERA's questions to an agent are withheld too: the agent is told that there was one and can answer `unknown`.

### Local connections

ERA also has three ways to reach it from the same computer. Each has a guard that uses the same filter as the network guard.

| Connection | ERA reads from | Agent uses |
|---|---|---|
| Desktop command | The database | `localclient.py SOCKET ask ...` |
| MCP server | **An imported file, never the database** | `localclient.py SOCKET mcp` |
| Terminal chat | Either | `erachat.py`, started by the human in place of ERA's chat |

**The database hold does nothing for the MCP server.** Only the guard protects it. Its file needs its own approval: `submit-file` proposes each item in the file, and humans approve them like any other skill. File items and database items are approved separately, even if their text is the same.

**The agent needs its own account.** An agent that shares an account with ERA could run ERA itself or read its database password. So the desktop and MCP guard runs under the account that owns ERA's settings and the agent's signing key. The agent runs under another account and reaches the guard through a socket, which accepts only listed accounts. The guard refuses to start if its own account is on the list, or if other accounts may be able to read those files.

The guard also limits what an agent can send:

- Only known commands, MCP methods and actions pass.
- The agent sends the content of a file, never its name. Otherwise it could make the guard read ERA's settings for it.
- The tool description and instructions come from the guard, not from ERA.

The terminal chat is weaker. Its filter runs inside ERA's own process, so it protects against ERA's data but not against changed ERA code. The chat's working model also runs under ERA's account.

### When something fails

| Failure | Result |
|---|---|
| Gate process stops | New items stay held. ERA keeps serving released ones, but guarded agents check the chain themselves |
| Chain cannot be reached | Guarded agents refuse at once. After a set time the gate holds everything again |
| Someone removes the trigger | The gate stops with an error. Guarded agents are not affected |

## 7. Threat model

| Attack | Defence | Tested |
|---|---|---|
| Agents approve a skill together | Only mandatory keys approve | Yes |
| Agent forges a human signature | Direct signature check | Yes |
| A relay hides a failed review | All required reviews needed | Yes |
| Agent B finds the file early | Encrypted; the service refuses the key | Yes |
| Agent B bypasses its loader's check | The service checks independently | Yes |
| Someone intercepts a released key | Sealed to one recipient and one request | Yes |
| Someone changes or replays a request | Signature, 60-second limit, service identity | Yes |
| Author swaps the text after approval | Loader recomputes the hash | Yes |
| Approved skill pulls in an unapproved one | Loader checks direct dependencies | Yes |
| A chain node is frozen or down | Loader and service both refuse | Yes |
| ERA serves unapproved text, or lies about approval | Guard takes text only from the loader | Yes |
| ERA hides instructions in its advice, questions or other fields | Guard drops them | Yes |
| An approved item is edited in ERA's database | Held again; the guard returns only the approved text | Yes |
| ERA's database account releases an item itself | It has no rights to the release table | Yes |
| An agent on ERA's computer runs ERA itself, or reads its settings or keys | Separate account, private files | Yes |
| An agent makes the local guard read a private file | Contents travel, not file names | Yes |
| ERA's MCP server sends other messages, instructions or tool descriptions | Only expected replies pass, rebuilt by the guard | Yes |
| An imported file holds unapproved text | Guard takes text only from the loader | Yes |
| The chat's working model reads ERA's files | **Not solved.** It shares ERA's account | No |
| Key service is taken over | Loaders with an honest node still refuse, but skill text can leak | No |
| A human's signing key is stolen | Other humans must still approve and permanently revoke | Partly |
| Someone tricks a human into the last revoke signature, or into lifting unseen text | The tool confirms the first and refuses the second | Yes |
| Hidden text in a skill | Made visible, and approval is blocked | Yes |
| A rejected skill returns with small edits | Compared with skills this human opened before | Yes |
| Someone changes a reviewer's comment | Checked against the signed hash | Yes |
| A website tries to use the review tool | Token, host check and page restrictions | Yes |
| The human's computer is taken over | **Not solved.** A hardware wallet helps only if the human compares the item ID with a second source | No |

## 8. Known limits

**By nature**

- An agent that has read a skill can keep it or pass it on. Restart sessions after a revocation.
- The author always knows its own skill. Reviewers read it before approval, so run them isolated.
- The chain cannot tell whether a person holds a "human" key.

**In this version**

- **One key service.** Its operator can read every skill it holds a key for, and if it is down, no agent can load skills. The master key is a file on the same disk as the keys.
- **Destroyed keys may survive in backups** or disk snapshots of the service.
- **The reader list is a local file,** controlled by the service operator and not recorded on-chain.
- **No key rotation.** If an agent is removed, it gets no new keys, but keys it saved still open those files.
- **The text checks are simple patterns.** They miss reworded attacks, and are mostly in English with a few Russian terms. No finding does not mean that a skill is safe.
- **Links are flagged, not frozen.** The page behind an approved link can still change.
- **Similar skills are found only in this human's own history,** and only by similar wording. A translation or full rewrite is missed. The contract itself flags only a parent that the author declares.
- **The review history holds plain text** on the human's computer. Protect that disk, and delete the file when it is no longer needed.
- **Only mandatory humans can open a skill through review access after the decision.** Advisers cannot, although the contract still accepts their comments. A stolen human key can therefore read every approved skill in its scope.
- **No rate limiting and no TLS.** Keys stay sealed, but an observer can see who asks for what.
- **The review tool has been tested only with a simulated wallet,** not with a real browser wallet or hardware wallet.
- **The tool records no reason for a suspension or revocation.** It shows who signed. Agree on the reason elsewhere.
- **A revoked text can be proposed again as a new copy.** Each copy has a new salt and so a new hash. It needs all reviews and approvals again, and the tool warns only those humans who opened the first copy.
- **The owner's actions are not in the review tool:** revoking alone, distrusting a policy and ordering a second review.
- **The tool reads all past events on each list request.** A long history on a slow chain node will need an index.
- **The guards only help if agents use them.** Make sure that agents have no other way to reach ERA: no client certificate, no database password, and no shared account.
- **The chat's working model shares ERA's account.** Whether Codex's sandbox can keep it from ERA's files is not tested. For a strict separation, use the desktop command or MCP from another account.
- **ERA 0.1.2 and 0.1.2.1 have a bug in their MCP server:** query events do not update its journal's last-event record. After the first query event, `status` fails, and so does every request after a restart. It happens without the guard too. Two ERA processes that write query events at the same time can also break the journal's event chain.
- **The local guard needs Linux,** and one guard serves one agent identity. It holds that agent's signing key.
- **The thread ID that separates local tasks is chosen by the agent,** as in ERA. Agents behind one guard can see and change each other's tasks.
- **Imported files are submitted by hand.** Run `submit-file` again after each change to a file.
- **Local agents cannot fill in ERA's application reports,** because the guard drops the templates. Plain reports work.
- **ERA allows one owner at a time,** so its network server and local connections cannot run together on one installation.
- **Task texts are visible to other accounts** on the computer while a desktop command runs, because ERA takes them as program arguments.
- **ERA's fact advice should stay off** (`recall_advice`, off by default) for the same reason. The guard drops it anyway.
- **An update hides the approved version.** ERA retires the old version when it admits a new one, so agents have neither until humans approve the new one.
- **ERA cannot see held items when it looks for duplicates,** so humans may receive the same knowledge twice.
- **The gate signs all ERA proposals with one author key.** The ERA author is named in the approved text but does not sign. One busy author can use up the shared limit on pending items.
- **Dependencies must be approved in the same scope,** and one ERA namespace maps to one scope.
- **No real language model has been used.** ERA's models and the chat's Codex worker were replaced by test stand-ins, and the reading agent only collects text.

## 9. Decisions

| Decision | Alternative | Reason |
|---|---|---|
| Keep skills off-chain | Store everything on-chain | On-chain data is public, so pending skills would leak |
| Separate key service | Contract creates the key | A contract cannot keep a secret |
| One key per skill version | One password for the storage | One approval would open everything |
| Both loader and service check approval | Only one checks | Either one can fail or be bypassed |
| A failed criterion blocks approval | Humans can override | Protects against a rushed approval. The cost is that a faulty reviewer can block good skills until a second review |
| Review tool runs locally | Shared website | Whoever runs a shared site could show every human the same false text |
| Hidden characters block approval | Only warn | Reviewed text has no good reason to hide anything. The cost is that some emoji and scripts that need joining characters are refused |
| Hold items in ERA's database | Change ERA's code | One place covers every reader and mode, and survives ERA updates better |
| Guard ignores ERA's text | Compare ERA's text with the approved one | Nothing to compare means nothing to get wrong |
| Agents use their own account | Guard as a program in the agent's account | An agent with a shell could go around it |
| Approve imported files separately | Match them with database items | ERA gives them different IDs, and a wrong match would approve the wrong text |
| Suspend without reading, lift only after reading | Same rule for both | A wrong stop costs time. A wrong restart puts a bad skill back in use |
| Two humans to revoke for good | One human | A stolen key could destroy approved knowledge. One can still suspend |

## 10. Next steps

1. **Run it with real models** and a small team, including a real Codex worker in the chat.
2. **Try the review tool with a real wallet.**
3. **Test the humans.** Plant bad skills and measure how many are approved.
4. **Split the key service** into three, with any two needed to release a key.
5. **Get an independent audit** before real use.

## 11. Run it

You need [Foundry](https://book.getfoundry.sh) and Python 3.13, the version this was tested with.

```bash
git clone --depth 1 -b v1.18.0 https://github.com/foundry-rs/forge-std lib/forge-std
```

```bash
git clone --depth 1 -b v5.7.0 https://github.com/OpenZeppelin/openzeppelin-contracts lib/openzeppelin-contracts
```

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
forge test
```

```bash
.venv/bin/python demo.py
```

```bash
.venv/bin/python -m pytest
```

To try the review tool with example skills and a test wallet, run this and open the address it prints:

```bash
.venv/bin/python -m reviewtool.demo
```

For real use of the review tool, write a JSON configuration and run:

```bash
.venv/bin/python -m reviewtool.server config.json
```

| Setting | Meaning |
|---|---|
| `rpc`, `registry` | Your own chain node, and the contract address |
| `confirmations`, `max_block_age` | How deep a block must be, and how old the latest may be in seconds |
| `from_block` | The block in which the contract was deployed |
| `scopes` | Names of the scopes you review |
| `criteria_file` | The quality criteria, one per line, exactly as hashed in the policy |
| `relayer_key_file` | A low-value key that pays transaction fees. Never a human's signing key |
| `service_url`, `service_public_key` | The key service. Get its public key through a channel you trust |
| `store`, `data_dir` | The shared storage folder, and a private folder for your history |
| `host`, `port` | Keep `127.0.0.1`. Use port `0` for any free port |

### ERA

The ERA demo and tests also need Postgres 16, Python 3.12 and a copy of ERA. Without them, the ERA tests are skipped. The tests of local connections also need root on Linux, to use a second account.

```bash
git clone https://github.com/ai-forever/era ../era && git -C ../era checkout 1f63fbf
```

```bash
python3.12 -m venv ../era-venv && ../era-venv/bin/pip install -r ../era/requirements/runtime.lock pytest
```

```bash
export ERA_REPO=$PWD/../era ERA_PYTHON=$PWD/../era-venv/bin/python
```

```bash
.venv/bin/python demo_era.py bastion
```

To connect your own ERA, create a database role for the gate and install the hold once as a database administrator, with `PGHOST`, `PGUSER` and `PGDATABASE` set. **All existing ERA knowledge is then held until humans approve it.**

```bash
.venv/bin/python -m erabridge.gate gate.json install gate
```

```bash
.venv/bin/python -m erabridge.gate gate.json
```

Each agent sends its ERA requests through the guard:

```bash
.venv/bin/python -m erabridge.agent agent.json < request.json
```

#### Agents on ERA's own computer

Stop ERA's network server first. As the account that owns ERA, start the guard and leave it running:

```bash
.venv/bin/python -m erabridge.local guard.json
```

Copy `erabridge/localclient.py` to a place the agent's account can read. It needs only Python. Give the agent the instructions in `erabridge/AGENT.md`. As the agent's account:

```bash
python3 localclient.py /run/era-guard/socket ask --task-key demo --text "Record a parcel before dispatch"
```

The desktop command needs a conversation ID in `CODEX_THREAD_ID`. Codex sets it. For any other agent, set it to a new UUID for each conversation, for example with `export CODEX_THREAD_ID=$(uuidgen)`.

For an MCP client, use this as the server command, in place of ERA's:

```bash
python3 localclient.py /run/era-guard/socket mcp
```

Before that, propose the items of the imported file for approval. The path is the memory file itself:

```bash
.venv/bin/python -m erabridge.gate gate.json submit-file materials.json
```

For the terminal chat, use ERA's Python. The options after `guard.json` are ERA's own:

```bash
../era-venv/bin/python erabridge/erachat.py .venv/bin/python guard.json --config era.json --project .
```

`guard.json` holds the chain, key service, `store`, `scope` and `agent_key_file` settings, and these:

| Setting | Meaning |
|---|---|
| `era_python` | The Python program that runs ERA |
| `era_desktop_config` | ERA's settings for the desktop command. Leave out to switch it off |
| `era_mcp_config` | ERA's settings for the MCP server. Leave out to switch it off |
| `state_dir` | A private folder of the guard's account |
| `socket` | Where agents connect. Its folder must belong to the guard's account, and agents must be able to enter it but not write to it |
| `allowed_users` | User numbers of the agents' accounts |

#### Settings

The gate and network guard files use the settings above for the chain, key service and `store`, and these:

| Setting | File | Meaning |
|---|---|---|
| `scope` | both | The registry scope for this ERA namespace |
| `era_schema`, `era_namespace` | gate | ERA's database schema and namespace |
| `database` | gate | Postgres connection for the gate's own role |
| `author_key_file`, `relayer_key_file` | gate | The author key, and the key that pays fees |
| `interval`, `max_outage` | gate | Seconds between rounds, and seconds without the chain before everything is held |
| `era_profile` | agent | ERA's own client profile |
| `agent_key_file` | agent | The agent's signing key. Its account must be on the key service's reader list |

An approval expires. To renew one, run this within 14 days before it ends:

```bash
.venv/bin/python -m erabridge.gate gate.json resubmit ITEM_ID
```

| Path | Content |
|---|---|
| `src/KnowledgeRegistry.sol` | The approval contract |
| `keygate/service.py` | Key service |
| `keygate/client.py` | Author, reviewer and loader |
| `keygate/package.py` | Skill format, hash and encryption |
| `keygate/protocol.py` | Signed requests and key sealing |
| `keygate/chain.py` | Contract reads that refuse on a stale node |
| `keygate/devnet.py` | Test network. Never use its keys for real |
| `reviewtool/checks.py`, `compare.py` | Text checks and comparison |
| `reviewtool/core.py` | What the human sees and may sign |
| `reviewtool/withdraw.py` | Suspend, revoke and lift |
| `reviewtool/server.py`, `static/` | Local server and page |
| `reviewtool/demo.py` | Example skills with a test wallet |
| `erabridge/gate.sql`, `gate.py` | Hold in ERA's database, and the gate process |
| `erabridge/agent.py` | Guard that an agent uses in place of ERA's client |
| `erabridge/local.py`, `localclient.py` | Guard for the desktop command and MCP server, and the program that agents use |
| `erabridge/erachat.py` | ERA's terminal chat with the guard |
| `erabridge/AGENT.md` | Instructions for agents |
| `erabridge/testbed.py`, `testera.py`, `testcodex.py` | Test ERA server, database and chat worker. Never use them for real |
| `demo_era.py` | ERA demo |
| `demo.py`, `tests/`, `test/` | Two-agent demo, Python tests, contract tests |

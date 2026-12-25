# Knowledge Registry for ERA

**AI agents learn a shared skill only after humans approve it.**

[ERA](https://github.com/ai-forever/era) lets AI agents share what they learn. In its default mode, AI reviewers decide on their own what other agents may use. This project adds a human decision that agents cannot forge or skip:

- **A smart contract records every approval.** AI reviewers check the quality criteria first, and one failed criterion blocks the skill. Then every mandatory human must sign with their own key.
- **Skills stay encrypted until then.** A key service releases a skill's key only while the contract says it is approved.
- **Humans can stop a skill at any time.** One signature suspends it. Two revoke it for good.
- **ERA's code stays unchanged.** A hold in its database and a guard beside each agent do the work.

> [!WARNING]
> This is a prototype. It has not been audited, and has run only on a local test chain with stand-ins for the AI models and the wallet. Do not protect anything valuable with it yet. Read the [known limits](DESIGN.md#8-known-limits) first.

![The review tool shows a skill's exact text. Hidden characters are made visible, and the Approve button is disabled.](docs/review-tool.png)

**[Watch the walkthrough](https://github.com/valentinalexeev/era-knowledge-registry/releases/download/walkthrough-v1/walkthrough_1.mp4)** (4:35, with narration and subtitles). It explains ERA and the roles, then follows a useful skill and a malicious one. [How it was made](walkthrough/README.md).

## Try it

You need Python 3.13, [Foundry](https://getfoundry.sh) 1.5 and Git. ERA is not needed for this part.

Get the two contract libraries:

```bash
git clone --depth 1 -b v1.18.0 https://github.com/foundry-rs/forge-std lib/forge-std
```

```bash
git clone --depth 1 -b v5.7.0 https://github.com/OpenZeppelin/openzeppelin-contracts lib/openzeppelin-contracts
```

Install the Python packages:

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

Build the contract:

```bash
forge build
```

Watch one agent write a skill and another learn it only while the approval stands:

```bash
.venv/bin/python demo.py
```

Review example skills yourself, with a test wallet. Open the address it prints:

```bash
.venv/bin/python -m reviewtool.demo
```

## Test it

```bash
forge test
```

```bash
.venv/bin/python -m pytest
```

Tests that need ERA are skipped until you [set it up](DESIGN.md#era). They were last run against ERA 0.1.2.1, commit `1f63fbf`.

## Learn more

[DESIGN.md](DESIGN.md) explains the contract, the threat model, the decisions and how to connect your own ERA. [SECURITY.md](SECURITY.md) says how to report a vulnerability.

## Relation to ERA

This is an independent project. It is not made or endorsed by ERA's authors. It contains none of ERA's code: you install ERA yourself, and the tests use your copy.

## License

[MIT](LICENSE). ERA, OpenZeppelin Contracts, Forge Standard Library and the Python packages are not included here and have their own licenses.

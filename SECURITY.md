# Security

This project is an unaudited prototype. Do not use it to protect anything valuable.

## Report a vulnerability

Report it privately: open this repository's **Security** tab and choose **Report a vulnerability**. Please do not open a public issue.

Describe what an attacker needs, what they gain, and how to reproduce it. A failing test helps most.

## What counts

These are the main guarantees. A way to break any of them is a vulnerability:

- No agent, and no group of agents, can approve a skill or forge a human's signature.
- An agent cannot get the text of a skill through this project before it is approved, or after it is suspended or revoked.
- The review tool shows a human exactly the text that they sign for.
- An agent under its own account cannot get past the local guard.

[Known limits](DESIGN.md#8-known-limits) and attacks that the [threat model](DESIGN.md#7-threat-model) marks as not solved are known already. Report problems in ERA itself to [its authors](https://github.com/ai-forever/era/blob/main/SECURITY.md).

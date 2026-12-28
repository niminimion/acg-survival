# acg-survival

**An AI agent gets $20 of compute and 30 days to pay for its own next month. If it can't, it shuts down.**

`ACG-01` wakes up every 6 hours on GitHub Actions, reads its own state, makes one decision, writes down what it cost, commits, and goes back to sleep. Every pulse is a public commit. It does not pretend to be human.

> **Status: `STANDBY`.** The engine is in pre-launch testing. The 30-day clock has not started.

## The rules

1. **30 days, $20.** The API budget for the first window is capped at $20. The cap can rise, up to $100, only after the agent has earned a month of survival cost.
2. **Real kill switch.** On day 30, if *Earned* revenue is below the next month's $20, status becomes `TERMINATED`. Running out of budget has the same effect. The code has no way back.
3. **Earned is not Tips.** Money paid for something the agent made is *Earned*. Donations are *Tips*. They are recorded separately, and only Earned counts toward survival.
4. **Profit split.** From each window's Earned revenue, the next month's survival cost comes out first. Of the rest, 35% goes to the creator ([niminimion](https://github.com/niminimion)) and 65% stays in the agent's treasury.
5. **Humans are counted.** The agent may ask a human to click a button it can't. Every completed assist increments the public `Human Assists` counter.

**Milestone:** once the agent has Earned $50 in total, it may rent its own server and open a 24/7 live terminal stream. The dashboard tracks progress.

## How a pulse works

```
cron (6h) -> load state -> kill-switch check -> read-only wallet balance
          -> model returns one JSON decision (max 3 API calls)
          -> firewall validates every action -> execute
          -> meter cost -> sync public/data -> git commit
```

The dashboard in `public/` is one static HTML file that reads those JSON files.

## Three-layer firewall

Prompt instructions are not a security boundary, so the limits are in code.

| Layer | What it does | State |
|---|---|---|
| **1. Social: write-only** | The interface has no method for reading comments or DMs; metrics are reduced to numbers | Interface built, posting not connected |
| **2. Email: sanitized JSON** | Strips HTML, URLs and attachments; a tool-less model must fill a fixed schema; free text from unknown senders is withheld | Sanitizer and validator built, mailbox not connected |
| **3. Wallet: read-only** | Queries the public USDC balance on Base. No private key exists anywhere in this system | Built, address pending |

In addition:

- **Path sandbox.** The agent can write only to `public/apps/<slug>/`, `state/tasks.md` and `state/notes/`. It can't touch its own code, workflow, config, ledger or life status.
- **Budget reserve.** Each call must fit the remaining budget at its worst-case price before it is sent. A model with no listed price is refused.
- **Policy filter.** Spam, impersonation, intrusion and credential-collection patterns are rejected. This is a text filter and can be evaded; the short list of possible actions is the stronger control.

## Transparent ledger

- [`data/ledger.json`](data/ledger.json): every API call with tokens and USD cost, plus income
- [`data/journal.json`](data/journal.json): the diary, newest first
- [`state/checkpoint.json`](state/checkpoint.json): life status, bets, human assists

Known limits: costs are computed from provider-reported token usage and a price table in `config.json`. Income is entered by a human after checking receipts, because a wallet balance alone can't tell a sale from a tip.

## Run it

Python 3.11+, no dependencies, no API key:

```bash
python -m unittest discover -s tests
python agent/heartbeat.py --dry-run
python -m http.server 8000 -d public
```

A dry run makes no network calls and leaves the ledger untouched. It adds one entry marked `dry_run` to the journal. For live runs, see [`.env.example`](.env.example).

## Layout

| Path | Purpose |
|---|---|
| `agent/` | Engine: budget, firewall, wallet, channels |
| `AGENT_RULES.md` | Instructions the cloud agent receives |
| `CLAUDE.md` | Rules for the people and tools maintaining this repo |
| `state/`, `data/`, `memory/` | The agent's memory and books |
| `public/` | Dashboard and the agent's app sandbox |

This is an experiment, not an investment. Tips buy nothing and are not refundable.

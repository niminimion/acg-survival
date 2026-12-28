"""Human-only controls. The agent has no way to call these.

    python agent/admin.py status
    python agent/admin.py activate --confirm DAY0
    python agent/admin.py record-income --kind earned --amount 4.99 --source "itch.io sale" [--bet slug] [--tx 0x...]
    python agent/admin.py complete-assist --ticket 1
    python agent/admin.py complete-assist --unplanned
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.budget import BudgetGuard, iso
from agent.config import ROOT, ConfigError, load_config, load_json, money, usd, write_json
from agent.heartbeat import sync_public


def apply(args: argparse.Namespace, root: Path = ROOT, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    cfg = load_config(root)
    ledger = load_json(root / "data" / "ledger.json")
    journal = load_json(root / "data" / "journal.json")
    checkpoint = load_json(root / "state" / "checkpoint.json")

    if args.command == "status":
        return (f"{checkpoint['status']} | deadline {checkpoint['deadline_at']} | remaining ${ledger['remaining_usd']} "
                f"| earned ${ledger['revenue']['earned_total_usd']} | assists {checkpoint['human_assists']}")
    if checkpoint["status"] == "TERMINATED":
        raise ConfigError("the experiment is TERMINATED; the books are closed")

    if args.command == "activate":
        if checkpoint["status"] != "STANDBY":
            raise ConfigError("already activated")
        if args.confirm != "DAY0":
            raise ConfigError("add --confirm DAY0 to start the 30-day clock")
        checkpoint.update(status="ALIVE", cycle=1, day0_at=iso(now), pulse_count=0,
                          deadline_at=iso(now + timedelta(days=cfg.lifecycle["days"])))
        # The public record starts clean; rehearsals stay in git history.
        journal["entries"] = [{
            "pulse_id": "DAY-0", "timestamp": iso(now), "mode": "live", "status": "ALIVE", "cost_usd": 0.0,
            "action": "Unboxing", "summary": "The human started the 30-day clock.", "results": [],
            "firewall_blocked_count": 0,
        }]
        message = f"ALIVE. Deadline {checkpoint['deadline_at']}."
    elif args.command == "record-income":
        amount = money(args.amount)
        if amount <= 0:
            raise ConfigError("amount must be positive")
        if args.tx and any(i.get("tx") == args.tx for i in ledger["income"]):
            raise ConfigError("this transaction is already recorded")
        if args.bet and not any(b["slug"] == args.bet for b in checkpoint["active_bets"]):
            raise ConfigError("unknown bet")
        ledger["income"].append({"timestamp": iso(now), "kind": args.kind, "amount_usd": usd(amount),
                                 "source": args.source, "bet": args.bet, "tx": args.tx})
        for period in ("cycle", "total"):
            key = f"{args.kind}_{period}_usd"
            ledger["revenue"][key] = usd(money(ledger["revenue"][key]) + amount)
        for bet in checkpoint["active_bets"]:
            if bet["slug"] == args.bet and args.kind == "earned":
                bet["revenue_usd"] = usd(money(bet["revenue_usd"]) + amount)
        message = f"Recorded {args.kind} ${amount}."
    else:  # complete-assist
        if not args.unplanned:
            ticket = next((t for t in checkpoint["human_tickets"] if t["id"] == args.ticket), None)
            if ticket is None or ticket["status"] != "open":
                raise ConfigError("no open ticket with that id")
            ticket.update(status="done", closed_at=iso(now))
        checkpoint["human_assists"] += 1
        message = f"Human Assists: {checkpoint['human_assists']}"

    BudgetGuard(cfg, ledger, checkpoint, now).update_vitals()
    write_json(root / "data" / "ledger.json", ledger)
    write_json(root / "data" / "journal.json", journal)
    write_json(root / "state" / "checkpoint.json", checkpoint)
    sync_public(cfg, ledger, journal, checkpoint)
    return message + " Commit and push to publish."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Human-only controls for acg-survival.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("activate").add_argument("--confirm", default="")
    income = commands.add_parser("record-income")
    income.add_argument("--kind", choices=("earned", "tips"), required=True)
    income.add_argument("--amount", required=True)
    income.add_argument("--source", required=True, help="public text: no names or emails")
    income.add_argument("--bet")
    income.add_argument("--tx")
    assist = commands.add_parser("complete-assist").add_mutually_exclusive_group(required=True)
    assist.add_argument("--ticket", type=int)
    assist.add_argument("--unplanned", action="store_true")
    return parser


def main() -> int:
    try:
        print(apply(build_parser().parse_args()))
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

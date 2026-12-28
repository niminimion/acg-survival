"""Metering and the kill switch.

Two independent breakers:
  1. a hard cap on model calls per pulse;
  2. a budget reserve: a call is sent only if its worst-case price fits.

TERMINATED is one-way. Nothing in this repository switches it back.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable

from agent.config import Config, ConfigError, money, usd

MILLION = Decimal(1_000_000)
ZERO = Decimal(0)
STATUSES = ("STANDBY", "ALIVE", "CRITICAL", "TERMINATED")


class Terminated(Exception):
    """The experiment is over. No further model calls, ever."""


class CallLimitReached(Exception):
    pass


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


class BudgetGuard:
    def __init__(self, cfg: Config, ledger: dict, checkpoint: dict, now: datetime,
                 persist: Callable[[], None] = lambda: None):
        if checkpoint.get("status") not in STATUSES:
            raise ConfigError(f"unknown status: {checkpoint.get('status')!r}")
        self.cfg, self.ledger, self.checkpoint = cfg, ledger, checkpoint
        self.now, self.persist = now, persist
        self.calls = 0
        self.pulse_cost = ZERO
        self.refresh()

    # --- derived amounts -------------------------------------------------

    @property
    def limit(self) -> Decimal:
        """Raising the cap above the base limit has to be paid for by past earnings."""
        base = money(self.cfg.raw["budget"]["limit_usd"])
        earned = money(self.ledger["revenue"]["earned_total_usd"])
        ceiling = self.cfg.budget_max if earned >= self.cfg.survival_cost else base
        return min(self.cfg.budget_limit, ceiling)

    @property
    def spent(self) -> Decimal:
        return money(self.ledger["spent_cycle_usd"])

    @property
    def remaining(self) -> Decimal:
        return max(ZERO, self.limit - self.spent)

    def refresh(self) -> None:
        self.ledger["budget_limit_usd"] = usd(self.limit)
        self.ledger["survival_cost_usd"] = usd(self.cfg.survival_cost)
        self.ledger["remaining_usd"] = usd(self.remaining)

    # --- kill switch -----------------------------------------------------

    def terminate(self, reason: str) -> None:
        self.checkpoint.update(status="TERMINATED", terminated_at=iso(self.now), termination_reason=reason)
        self.refresh()
        self.persist()
        raise Terminated(reason)

    def preflight(self) -> None:
        """Run before anything else in a pulse."""
        status = self.checkpoint["status"]
        if status == "TERMINATED":
            raise Terminated("locked")
        if status != "STANDBY":
            if not self.checkpoint.get("deadline_at"):
                raise ConfigError("status is live but deadline_at is missing")
            while self.now >= parse_iso(self.checkpoint["deadline_at"]):
                self._settle_cycle()
        if self.spent >= self.limit:
            self.terminate("budget_exhausted")
        self.update_vitals()

    def _settle_cycle(self) -> None:
        revenue = self.ledger["revenue"]
        earned = money(revenue["earned_cycle_usd"])
        if earned < self.cfg.survival_cost:
            self.terminate("deadline_reached_without_survival_revenue")
        profit = earned - self.cfg.survival_cost
        creator = round(profit * money(self.cfg.raw["profit_split"]["creator_pct"]) / 100, 8)
        self.ledger["distributions"].append({
            "cycle": self.checkpoint["cycle"],
            "settled_at": iso(self.now),
            "earned_usd": usd(earned),
            "survival_cost_usd": usd(self.cfg.survival_cost),
            "creator_usd": usd(creator),
            "agent_treasury_usd": usd(profit - creator),
            "paid_out": False,  # a human makes the transfer; this system holds no keys
        })
        self.ledger["spent_cycle_usd"] = 0.0
        revenue["earned_cycle_usd"] = 0.0
        revenue["tips_cycle_usd"] = 0.0
        deadline = parse_iso(self.checkpoint["deadline_at"]) + timedelta(days=self.cfg.lifecycle["days"])
        self.checkpoint["deadline_at"] = iso(deadline)
        self.checkpoint["cycle"] += 1
        self.refresh()
        self.persist()

    def update_vitals(self) -> None:
        """ALIVE <-> CRITICAL. STANDBY and TERMINATED are not touched here."""
        if self.checkpoint["status"] not in ("ALIVE", "CRITICAL"):
            return
        life = self.cfg.lifecycle
        time_left = parse_iso(self.checkpoint["deadline_at"]) - self.now
        funded = money(self.ledger["revenue"]["earned_cycle_usd"]) >= self.cfg.survival_cost
        low_budget = self.remaining <= self.limit * money(life["critical_budget_fraction"])
        low_time = time_left <= timedelta(days=life["critical_days_left"]) and not funded
        self.checkpoint["status"] = "CRITICAL" if low_budget or low_time else "ALIVE"

    # --- metering --------------------------------------------------------

    def price(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> Decimal:
        table = self.cfg.price()
        cached_tokens = min(cached_tokens, input_tokens)
        cached_rate = money(table.get("cached_input", table["input"]))
        return ((input_tokens - cached_tokens) * money(table["input"])
                + cached_tokens * cached_rate
                + output_tokens * money(table["output"])) / MILLION

    def authorize(self, prompt: str) -> Decimal:
        """Reserve the worst case for the next call, or refuse it."""
        if self.calls >= self.cfg.max_llm_calls:
            raise CallLimitReached(f"{self.cfg.max_llm_calls} calls per pulse")
        # A token covers at least one byte, so the byte count bounds the token count.
        worst = self.price(len(prompt.encode("utf-8")) + 200, self.cfg.max_output_tokens)
        if worst > self.remaining:
            self.terminate("budget_exhausted")
        self.calls += 1
        return worst

    def record(self, pulse_id: str, usage: dict | None, worst: Decimal, maybe_billed: bool = True) -> Decimal:
        """Book one call. Unknown usage is booked at the worst case, never at zero."""
        usage = usage if isinstance(usage, dict) else {}
        tokens_in = _count(usage.get("prompt_tokens"))
        # Some providers leave reasoning tokens out of completion_tokens but not out of the total.
        tokens_out = max(_count(usage.get("completion_tokens")), _count(usage.get("total_tokens")) - tokens_in)
        details = usage.get("prompt_tokens_details")
        cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else 0
        estimated = tokens_in == 0
        if not maybe_billed:
            cost, estimated = ZERO, False
        elif estimated:
            cost = worst
        else:
            cost = self.price(tokens_in, tokens_out, cached)
            reported = usage.get("cost")  # OpenRouter reports the charged amount
            if isinstance(reported, (int, float)) and not isinstance(reported, bool) and reported > 0:
                cost = max(cost, money(reported))

        self.pulse_cost += cost
        self.ledger["spent_cycle_usd"] = usd(self.spent + cost)
        self.ledger["spent_total_usd"] = usd(money(self.ledger["spent_total_usd"]) + cost)
        self.ledger["api_calls"].append({
            "timestamp": iso(self.now), "pulse_id": pulse_id, "model": self.cfg.model,
            "input_tokens": tokens_in, "cached_tokens": cached, "output_tokens": tokens_out,
            "cost_usd": usd(cost), "estimated": estimated,
        })
        day = iso(self.now)[:10]
        daily = self.ledger["daily"]
        if not daily or daily[-1]["date"] != day:
            daily.append({"date": day, "cost_usd": 0.0, "calls": 0, "tokens": 0})
        daily[-1]["cost_usd"] = usd(money(daily[-1]["cost_usd"]) + cost)
        daily[-1]["calls"] += 1
        daily[-1]["tokens"] += tokens_in + tokens_out
        self.refresh()
        self.persist()  # on disk before anything else can fail
        return cost

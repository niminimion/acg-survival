"""Configuration: config.json plus environment overrides, and JSON storage."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent.parent

# Hard ceilings. config.json and the environment can only be stricter than these.
HARD_MAX_LLM_CALLS = 3
HARD_MAX_BUDGET_USD = Decimal("100")


class ConfigError(Exception):
    pass


def money(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ConfigError(f"not a number: {value!r}") from None
    if not result.is_finite():
        raise ConfigError(f"not a finite number: {value!r}")
    return result


def usd(value: Decimal) -> float:
    """JSON representation of a dollar amount (8 decimals: sub-cent token costs)."""
    return float(round(value, 8))


def load_json(path: Path) -> dict:
    """Missing or corrupt state is fatal. Recreating it would reset the budget."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"missing file: {path.name}") from None
    except ValueError as exc:
        raise ConfigError(f"corrupt JSON in {path.name}: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must hold a JSON object")
    return data


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def write_json(path: Path, data: dict) -> None:
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


@dataclass
class Config:
    root: Path
    raw: dict
    dry_run: bool
    llm_mode: str
    base_url: str
    model: str
    max_output_tokens: int
    max_tokens_param: str
    json_mode: bool
    max_llm_calls: int
    budget_limit: Decimal
    budget_max: Decimal
    survival_cost: Decimal
    api_key: str = field(default="", repr=False)
    fallback_models: tuple[str, ...] = ()
    telegram_token: str = field(default="", repr=False)
    telegram_chat_id: str = field(default="", repr=False)

    @property
    def runtime(self) -> dict:
        return self.raw["runtime"]

    @property
    def lifecycle(self) -> dict:
        return self.raw["lifecycle"]

    def price(self, model: str | None = None) -> dict:
        model = model or self.model
        entry = self.raw["pricing"]["models"].get(model)
        if not isinstance(entry, dict):
            raise ConfigError(f"model {model!r} has no entry in config.json -> pricing, so it cannot be metered")
        if self.llm_mode == "free" and not entry.get("free"):
            raise ConfigError(f"LLM_MODE=free but {model!r} is not marked free")
        return entry


def load_config(root: Path = ROOT, env: Mapping[str, str] | None = None, force_dry_run: bool = False) -> Config:
    env = os.environ if env is None else env
    raw = load_json(root / "config.json")

    def get(name: str) -> str:
        # GitHub passes unset secrets and variables as empty strings.
        return (env.get(name) or "").strip()

    dry_value = get("DRY_RUN").lower()
    # Only an explicit "false" goes live. A typo stays a dry run.
    dry_run = (dry_value not in {"false", "0", "no"}) if dry_value else raw["runtime"]["dry_run"] is not False

    mode = (get("LLM_MODE") or raw["llm"]["mode"]).lower()
    if mode not in raw["llm"]["profiles"]:
        raise ConfigError(f"unknown LLM_MODE: {mode!r}")
    profile = raw["llm"]["profiles"][mode]
    base_url = (get("LLM_BASE_URL") or profile["base_url"]).rstrip("/")
    if not base_url.startswith("https://"):
        raise ConfigError("LLM_BASE_URL must use https")

    budget = raw["budget"]
    budget_max = min(money(budget["max_limit_usd"]), HARD_MAX_BUDGET_USD)
    limit = money(get("BUDGET_LIMIT_USD") or budget["limit_usd"])
    if limit <= 0:
        raise ConfigError("budget limit must be positive")

    model = get("LLM_MODEL") or profile["model"]
    return Config(
        root=root,
        raw=raw,
        dry_run=force_dry_run or dry_run,
        llm_mode=mode,
        base_url=base_url,
        model=model,
        fallback_models=tuple(m for m in profile.get("fallback_models", ()) if m != model),
        max_output_tokens=int(profile["max_output_tokens"]),
        max_tokens_param=profile.get("max_tokens_param", "max_tokens"),
        json_mode=bool(profile.get("json_mode")),
        max_llm_calls=max(1, min(int(raw["runtime"]["max_llm_calls_per_pulse"]), HARD_MAX_LLM_CALLS)),
        budget_limit=limit,
        budget_max=budget_max,
        survival_cost=money(budget["survival_cost_usd"]),
        api_key=get("LLM_API_KEY"),
        telegram_token=get("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=get("TELEGRAM_CHAT_ID"),
    )

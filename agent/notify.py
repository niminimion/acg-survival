"""Optional three-line Telegram brief. Send-only: updates are never read."""
from __future__ import annotations

from agent.config import Config
from agent.net import NetError, post_json


def build_brief(agent_name: str, checkpoint: dict, ledger: dict, entry: dict) -> str:
    return "\n".join([
        f"{agent_name} {checkpoint['status']} | {entry['pulse_id']}",
        f"API left ${ledger['remaining_usd']:.2f} | Earned ${ledger['revenue']['earned_total_usd']:.2f} "
        f"| Assists {checkpoint['human_assists']}",
        entry["action"][:200],
    ])


def send(cfg: Config, text: str) -> str:
    if not (cfg.telegram_token and cfg.telegram_chat_id):
        return "skipped"
    try:
        post_json(f"https://api.telegram.org/bot{cfg.telegram_token}/sendMessage",
                  {"chat_id": cfg.telegram_chat_id, "text": text, "disable_web_page_preview": True}, timeout=15)
    except NetError as exc:
        return f"failed: {exc}"
    return "sent"

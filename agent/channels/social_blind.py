"""Firewall layer 1: write-only social channel.

There is deliberately no method here that returns text written by other
people. Do not add one: replies and DMs are a prompt-injection path.

Skeleton: posts are validated but not sent. Phase 3 connects a platform.
"""
from __future__ import annotations

from agent.security import SecurityViolation, check_content

LIMITS = {"bluesky": 300, "x": 280}
METRICS = ("impressions", "likes", "reposts", "clicks", "followers")


class BlindSocialChannel:
    def __init__(self, enabled: bool = False, platforms: tuple[str, ...] = ("bluesky", "x")):
        self.enabled = enabled
        self.platforms = platforms

    def publish(self, platform: object, text: object, secrets: tuple[str, ...] = ()) -> str:
        if platform not in self.platforms or platform not in LIMITS:
            raise SecurityViolation("unknown platform")
        text = check_content(text, secrets, max_bytes=4000)
        if not text.strip() or len(text) > LIMITS[platform]:
            raise SecurityViolation("post length out of range")
        if not self.enabled:
            return "skipped: channel disabled"
        return "skipped: no platform connected yet"

    @staticmethod
    def numeric_metrics(raw: dict) -> dict[str, int]:
        """Reduce a platform response to known integer counters. Text is dropped."""
        return {k: raw[k] for k in METRICS if type(raw.get(k)) is int and raw[k] >= 0}

    def firewall_state(self) -> dict:
        return {"comments": "BLIND", "dms": "OFF", "posting": "ON" if self.enabled else "OFF"}

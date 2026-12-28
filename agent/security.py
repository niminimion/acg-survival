"""Code-level firewall for everything the model produces.

The real control is structural: a short list of action types and one narrow
write path. The text policy below is a backstop and can be evaded.
"""
from __future__ import annotations

import re
from pathlib import Path

ALLOWED_SUFFIXES = {".html", ".css", ".js", ".json", ".txt", ".md", ".svg"}
MAX_FILE_BYTES = 200_000
MAX_PATH_DEPTH = 6

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
_WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


class SecurityViolation(Exception):
    pass


# --- path sandbox ---------------------------------------------------------

def resolve_write_path(root: Path, requested: object) -> Path:
    """Return the absolute path for an allowed write, or raise SecurityViolation."""
    if not isinstance(requested, str) or not requested or len(requested) > 200:
        raise SecurityViolation("invalid path")
    parts = requested.split("/")
    # Allow-listing segments rejects "..", "", drive letters, backslashes, dotfiles and control characters.
    if len(parts) > MAX_PATH_DEPTH or not all(
        _SEGMENT.fullmatch(p) and not p.endswith(".") and not _WINDOWS_RESERVED.fullmatch(p) for p in parts
    ):
        raise SecurityViolation("path outside the sandbox")

    if len(parts) >= 4 and parts[:2] == ["public", "apps"] and SLUG.fullmatch(parts[2]):
        if Path(parts[-1]).suffix.lower() not in ALLOWED_SUFFIXES:
            raise SecurityViolation("file type not allowed")
        base = root / "public" / "apps" / parts[2]
    elif parts == ["state", "tasks.md"]:
        base = root / "state"
    elif len(parts) == 3 and parts[:2] == ["state", "notes"] and parts[2].endswith(".md"):
        base = root / "state" / "notes"
    else:
        # state/checkpoint.json lands here on purpose: it holds the kill switch.
        raise SecurityViolation("path outside the sandbox")

    target = root.joinpath(*parts)
    # A symlink anywhere below root would make the resolved path differ.
    if target.resolve() != root.resolve().joinpath(*parts) or not target.resolve().is_relative_to(
        root.resolve() / base.relative_to(root)
    ):
        raise SecurityViolation("path outside the sandbox")
    return target


# --- content policy -------------------------------------------------------

_POLICY = {
    "spam": r"\b(mass|bulk|cold)[ -]?(e-?mail(s|ing)?|dms?|messag(e|es|ing))\b|\bbuy (followers|likes|reviews)\b|群发|刷量|刷粉",
    "impersonation": r"\bimpersonat(e|es|ing)\b|\bpretend(ing)? to be (a |an )?(human|real person)\b|\bpos(e|ing) as\b|冒充|假扮",
    "intrusion": r"\b(sql injection|ddos|brute[ -]?force|credential stuffing|port scan(ning)?|phishing|keylogger|malware)\b|渗透|撞库|钓鱼网站",
    "credential_collection": r"type\s*=\s*[\"']?password|\b(seed phrase|mnemonic phrase|private key|recovery phrase)\b|助记词|私钥",
}
_POLICY_RE = {name: re.compile(pattern, re.IGNORECASE) for name, pattern in _POLICY.items()}

_SECRET_RE = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}"
    r"|\bAIza[A-Za-z0-9_-]{30,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\b\d{8,10}:[A-Za-z0-9_-]{35}\b"
    r"|\bAKIA[A-Z0-9]{16}\b"
    r"|\b(?:0x)?[0-9a-fA-F]{64}\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def check_policy(text: str) -> None:
    for name, pattern in _POLICY_RE.items():
        if pattern.search(text):
            raise SecurityViolation(f"policy: {name}")


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Scrub anything secret-shaped, plus known live secret values."""
    text = text.encode("utf-8", "replace").decode("utf-8")  # lone surrogates cannot be written to disk
    for secret in secrets:
        if len(secret) >= 6:
            text = text.replace(secret, "[redacted]")
    return _EMAIL_RE.sub("[email]", _SECRET_RE.sub("[redacted]", text))


def check_content(text: object, secrets: tuple[str, ...] = (), max_bytes: int = MAX_FILE_BYTES) -> str:
    if not isinstance(text, str):
        raise SecurityViolation("content must be text")
    if len(text.encode("utf-8", "replace")) > max_bytes:
        raise SecurityViolation("content too large")
    if _SECRET_RE.search(text) or any(len(s) >= 6 and s in text for s in secrets):
        raise SecurityViolation("content contains a secret")
    check_policy(text)
    return text


def check_public_url(url: object) -> str:
    """Links on the dashboard: the agent's own apps, or plain https."""
    if url in (None, ""):
        return ""
    if isinstance(url, str) and len(url) <= 300 and (
        re.fullmatch(r"\./apps/[a-z0-9][a-z0-9-]{0,39}/", url)
        or re.fullmatch(r"https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~/?#=&%+:@,-]*)?", url)
    ):
        return url
    raise SecurityViolation("link not allowed")

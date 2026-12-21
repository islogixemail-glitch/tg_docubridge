# -*- coding: utf-8 -*-
"""Structured funnel events -> Render stdout (one line per event, prefix [FUNNEL]).

Pure in-memory: no DB, no network. No PII: only chat_id, event, a sanitized
payload / button key / route and the DBxxxx order id. Never raises.
"""
import logging
import re
import sys
from typing import Any, Dict, Optional

PREFIX = "[FUNNEL]"
MAX_TOKEN = 64
_SAFE = re.compile(r"[^A-Za-z0-9_.:\-]")
_TICKET = re.compile(r"^DB\d{4,8}$")

logger = logging.getLogger("docubridge.funnel")
logger.setLevel(logging.INFO)
logger.propagate = False          # gunicorn/root config can neither swallow nor duplicate it


class _StdoutHandler(logging.StreamHandler):
    """Always writes to the *current* sys.stdout (survives stream swaps/reconfigure)."""

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _value):
        pass


if not any(getattr(h, "_funnel", False) for h in logger.handlers):
    _h = _StdoutHandler()
    _h.setFormatter(logging.Formatter("%(message)s"))
    _h._funnel = True
    logger.addHandler(_h)

_COUNTRY = {"Украина": "ua", "Україна": "ua", "Россия": "ru", "Росія": "ru",
            "Беларусь": "by", "Білорусь": "by"}


def sanitize(value: Any, default: str = "none") -> str:
    """Short safe token: [A-Za-z0-9_.:-], max 64 chars, never empty."""
    try:
        s = _SAFE.sub("_", str(value if value is not None else "").strip())[:MAX_TOKEN]
        return s or default
    except Exception:
        return default


def log_funnel(event: str, **fields: Any) -> None:
    try:
        parts = [PREFIX, "event=" + sanitize(event)]
        for k, v in fields.items():
            parts.append(f"{sanitize(k)}={sanitize(v)}")
        logger.info(" ".join(parts))
        for h in logger.handlers:
            h.flush()
    except Exception:
        pass


def route_key(data: Optional[Dict]) -> str:
    try:
        a = _COUNTRY.get((data or {}).get("from_country") or "")
        b = _COUNTRY.get((data or {}).get("to_country") or "")
        return f"{a}_{b}" if a and b else "unknown"
    except Exception:
        return "unknown"


def _reply_buttons() -> Dict[str, str]:
    """Known reply-keyboard labels -> stable key. Free text never matches."""
    out: Dict[str, str] = {}
    try:
        import docubridge_helpers as h
        for name in ("MENU_SEND", "MENU_RECEIVE", "MENU_TRACK", "MENU_ALLOWED", "MENU_MANAGER",
                     "BTN_APPLY", "BTN_CONFIRM", "BTN_CANCEL", "BTN_CALC", "BTN_MENU",
                     "BTN_BACK", "BTN_EDIT"):
            label = getattr(h, name, None)
            if isinstance(label, str) and label:
                out.setdefault(label, name.lower())
    except Exception:
        pass
    return out


_BUTTONS: Optional[Dict[str, str]] = None


def log_update(update: Any) -> None:
    """Classify a Telegram update (start / button) and log it. Never raises."""
    global _BUTTONS
    try:
        uid = getattr(update, "update_id", None)
        cq = getattr(update, "callback_query", None)
        if cq is not None:
            msg = getattr(cq, "message", None)
            chat = getattr(getattr(msg, "chat", None), "id", None) or getattr(getattr(cq, "from_user", None), "id", None)
            log_funnel("button", chat_id=chat, kind="callback", data=getattr(cq, "data", None), update_id=uid)
            return
        msg = getattr(update, "message", None)
        if msg is None:
            return
        chat = getattr(getattr(msg, "chat", None), "id", None)
        if getattr(getattr(msg, "chat", None), "type", "private") != "private":
            return
        text = getattr(msg, "text", None)
        if not isinstance(text, str):
            return
        s = text.strip()
        if s == "/start" or s.startswith("/start ") or s.startswith("/start@"):
            arg = s.split(None, 1)[1] if " " in s else ""
            log_funnel("start", chat_id=chat, payload=sanitize(arg, "direct") if arg else "direct", update_id=uid)
            return
        if s.split("@")[0] in ("/track", "/help", "/menu"):
            log_funnel("button", chat_id=chat, kind="command", data=s.split("@")[0][1:], update_id=uid)
            return
        if _BUTTONS is None:
            _BUTTONS = _reply_buttons()
        key = _BUTTONS.get(s)
        if key:
            log_funnel("button", chat_id=chat, kind="reply", data=key, update_id=uid)
    except Exception:
        pass

# -*- coding: utf-8 -*-
"""[FUNNEL] stdout event lines: format, sanitizing, no PII, no DB."""
import io
import logging
from types import SimpleNamespace as NS

import pytest

import docubridge_funnel_log as fl


@pytest.fixture
def out(monkeypatch):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(fl.logger, "handlers", [h])
    return buf


def _msg(text, chat=111, ctype="private", uid=1):
    return NS(update_id=uid, callback_query=None,
              message=NS(text=text, chat=NS(id=chat, type=ctype)))


def lines(buf):
    return [l for l in buf.getvalue().splitlines() if l]


def test_start_with_payload(out):
    fl.log_update(_msg("/start ua_ru__tg_ads_3"))
    assert lines(out) == ["[FUNNEL] event=start chat_id=111 payload=ua_ru__tg_ads_3 update_id=1"]


def test_start_without_payload(out):
    fl.log_update(_msg("/start"))
    assert lines(out) == ["[FUNNEL] event=start chat_id=111 payload=direct update_id=1"]


def test_payload_sanitized(out):
    fl.log_funnel("start", chat_id=1, payload="evil\nline [FUNNEL] x=1" + "a" * 200)
    (l,) = lines(out)
    pl = l.split("payload=")[1]
    assert "\n" not in pl and " " not in pl and len(pl) <= 64


def test_callback_button(out):
    upd = NS(update_id=5, callback_query=NS(data="quote:apply", message=NS(chat=NS(id=42)), from_user=NS(id=42)))
    fl.log_update(upd)
    assert lines(out) == ["[FUNNEL] event=button chat_id=42 kind=callback data=quote:apply update_id=5"]


def test_reply_button(out):
    import docubridge_helpers as h
    fl.log_update(_msg(h.MENU_SEND))
    assert lines(out) == ["[FUNNEL] event=button chat_id=111 kind=reply data=menu_send update_id=1"]


def test_free_text_and_pii_not_logged(out):
    for t in ["Меня зовут Иван Петров, +380671234567, ivan@mail.com", "Киев, ул. Крещатик 1", "привет"]:
        fl.log_update(_msg(t))
    assert lines(out) == []


def test_group_messages_ignored(out):
    fl.log_update(_msg("/start x", ctype="group"))
    assert lines(out) == []


def test_order_line(out):
    fl.log_funnel("order", chat_id=7, order_id="DB1234",
                  route=fl.route_key({"from_country": "Украина", "to_country": "Россия"}), payload="ua_ru")
    assert lines(out) == ["[FUNNEL] event=order chat_id=7 order_id=DB1234 route=ua_ru payload=ua_ru"]


def test_never_raises(out):
    class Bad:
        def __str__(self):
            raise RuntimeError("boom")
    fl.log_funnel("x", v=Bad())
    fl.log_update(object())


def test_no_db_calls(out, monkeypatch):
    import psycopg2
    def boom(*a, **k):
        raise AssertionError("DB touched")
    monkeypatch.setattr(psycopg2, "connect", boom)
    fl.log_update(_msg("/start ua_ru"))
    fl.log_funnel("order", chat_id=1, order_id="DB1000")
    assert len(lines(out)) == 2


def test_real_handler_writes_stdout(capsys):
    fl.log_funnel("start", chat_id=9, payload="direct")
    assert "[FUNNEL] event=start chat_id=9 payload=direct" in capsys.readouterr().out

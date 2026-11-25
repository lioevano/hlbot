from datetime import datetime, timezone

import pytest

from hlbot.config import RiskConfig
from hlbot.risk import DailyStop, account_room_notional, coin_cap_notional


def cfg(moeda=5.0, conta=3.0):
    return RiskConfig(moeda, conta, 5.0, frozenset(), frozenset())


def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def test_coin_cap():
    assert coin_cap_notional(cfg(moeda=5), 30, 1000) == 1500.0


def test_room_nunca_negativo():
    assert account_room_notional(cfg(conta=3), 1000, 3500) == 0.0


def test_room_positivo():
    assert account_room_notional(cfg(conta=3), 1000, 1000) == 2000.0


def test_stop_dispara_em_5pct():
    s = DailyStop(5)
    s.start(1000, utc("2026-11-24T10:00:00"))
    assert s.update(951, utc("2026-11-24T11:00:00")) is False
    assert s.update(950, utc("2026-11-24T12:00:00")) is True


def test_stop_reinicia_no_dia_seguinte():
    s = DailyStop(5)
    s.start(1000, utc("2026-11-24T23:00:00"))
    assert s.update(960, utc("2026-11-25T00:01:00")) is False
    assert s.ref_equity == 960
    assert s.day.isoformat() == "2026-11-25"


def test_update_antes_de_start_levanta():
    with pytest.raises(RuntimeError):
        DailyStop(5).update(1000, utc("2026-11-24T10:00:00"))


def test_start_com_referencia_nao_positiva_levanta():
    with pytest.raises(ValueError):
        DailyStop(5).start(0, utc("2026-11-24T10:00:00"))
    with pytest.raises(ValueError):
        DailyStop(5).start(float("nan"), utc("2026-11-24T10:00:00"))


def test_update_com_patrimonio_nao_finito_nao_dispara():
    s = DailyStop(5)
    s.start(1000, utc("2026-11-24T10:00:00"))
    assert s.update(float("nan"), utc("2026-11-24T11:00:00")) is False
    assert s.update(float("nan"), utc("2026-11-25T11:00:00")) is False
    assert s.ref_equity == 1000 and s.day.isoformat() == "2026-11-24"

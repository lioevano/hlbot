from hlbot.models import Decision, Leg, LegState, OrderIntent, OrderResult
from hlbot.store import Store


def _leg(**kw):
    base = dict(leader="0xabc", coin="BTC", state=LegState.IGNORADA, side=-1,
                ratio=0.25, leader_pos=-1.5, reason="stop")
    base.update(kw)
    return Leg(**base)


def test_leg_roundtrip(tmp_path):
    p = tmp_path / "sub" / "t.db"
    s = Store(p)
    leg = _leg()
    s.save_leg(leg)
    s.save_leg(_leg(coin="ETH", state=LegState.SEGUINDO, side=1, reason=None))
    s.close()
    s = Store(p)
    legs = s.load_legs()
    assert legs[("0xabc", "BTC")] == leg
    assert legs[("0xabc", "ETH")].reason is None
    assert legs[("0xabc", "ETH")].state is LegState.SEGUINDO
    s.close()


def test_save_leg_updates_and_delete(tmp_path):
    s = Store(tmp_path / "t.db")
    s.save_leg(_leg())
    s.save_leg(_leg(ratio=0.5))
    assert len(s.load_legs()) == 1
    assert s.load_legs()[("0xabc", "BTC")].ratio == 0.5
    s.delete_leg("0xabc", "BTC")
    assert s.load_legs() == {}


def test_state_survives_reopen(tmp_path):
    p = tmp_path / "t.db"
    s = Store(p)
    assert s.get_state("stop_dia") is None
    s.set_state("stop_dia", "2026-11-24")
    s.set_state("stop_dia", "2026-11-25")
    s.close()
    s = Store(p)
    assert s.get_state("stop_dia") == "2026-11-25"


def test_logs(tmp_path):
    s = Store(tmp_path / "t.db")
    s.log_leader_event("0xabc", "BTC", 0.0, 1.0, "ws")
    s.log_decision(Decision("0xabc", "BTC", "seguir", "ok", "d"))
    s.log_equity(123.4)
    s.log_order(OrderIntent("BTC", True, 0.1, False, True),
                OrderResult(True, 0.1, 100.0, None, raw={"a": 1}), 100.0)
    s.log_order(OrderIntent("BTC", False, 0.1, True, False),
                OrderResult(False, 0.0, None, "x", raw=object()), 100.0)
    n = lambda t: s._conn.execute(f"select count(*) from {t}").fetchone()[0]
    assert n("ordens") == 2
    assert n("eventos_lider") == 1
    assert n("decisoes") == 1
    assert n("patrimonio") == 1


def test_sim_roundtrip(tmp_path):
    p = tmp_path / "t.db"
    s = Store(p)
    assert s.load_sim() == (None, {})
    s.save_sim(900.0, {"BTC": (0.1, 50000.0), "ETH": (-1.0, 3000.0)})
    s.save_sim(800.0, {"BTC": (0.2, 51000.0)})
    s.close()
    s = Store(p)
    assert s.load_sim() == (800.0, {"BTC": (0.2, 51000.0)})

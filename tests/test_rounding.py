from hlbot.models import AccountState, CoinInfo, Decision, Leg, LegState, LeaderState, OrderIntent, OrderResult, Source
from hlbot.rounding import round_price, round_size


def test_round_size_trunca_para_zero():
    assert round_size(1.23456, 3) == 1.234
    assert round_size(-1.23456, 3) == -1.234
    assert round_size(-0.0009, 3) == 0.0
    assert round_size(5.0, 0) == 5.0
    assert round_size(0.29, 2) == 0.29  # sem erro de ponto flutuante


def test_round_price():
    assert round_price(1234.56, 0) == 1234.6
    assert round_price(0.00123456, 0) == 0.001235
    assert round_price(0.00123456, 2) == 0.0012
    assert round_price(123456.7, 0) == 123457.0


def test_modelos():
    leg = Leg("0xa", "BTC", LegState.SEGUINDO, 1, 0.5, 2.0)
    assert leg.reason is None and leg.leader_pos * leg.ratio == 1.0
    assert LegState.IGNORADA.value == "ignorada_ate_zerar"
    assert Source.WS.value == "ws"
    assert CoinInfo("BTC", 5, 40, False).sz_decimals == 5
    assert Decision("0xa", "BTC", "seguir", "x").detail == ""
    assert OrderIntent("BTC", True, 1.0, False, True).increase
    assert OrderResult(True, 1.0, 100.0, None).raw is None
    assert AccountState(10.0, {}).positions == {}
    assert LeaderState(10.0, {}, {"BTC": (10, True)}).leverage["BTC"] == (10, True)

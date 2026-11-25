import pytest

from hlbot.config import load_settings
from hlbot.executor import LiveExecutor, SimExecutor, make_live_executor
from hlbot.market import MarketData
from hlbot.models import CoinInfo, OrderIntent, OrderResult
from hlbot.store import Store

CI = CoinInfo("BTC", 3, 50, False)


class FakeMarket:
    def __init__(self, mids):
        self.mids = mids

    def mid(self, coin):
        return self.mids.get(coin)


def _sim(tmp_path, mids=None, slip=0.0, taxa=0.0, capital=1000.0, store=None):
    store = store or Store(tmp_path / "t.db")
    return SimExecutor(store, capital, FakeMarket(mids or {"BTC": 100.0}), slip, taxa), store


def _buy(sz=1.0, **kw):
    base = dict(coin="BTC", is_buy=True, sz=sz, reduce_only=False, increase=True)
    base.update(kw)
    return OrderIntent(**base)


def test_sim_compra_e_vende_com_pnl(tmp_path):
    ex, _ = _sim(tmp_path)
    r = ex.send(_buy(), 100.0, CI)
    assert r.ok and r.filled_sz == 1.0 and r.avg_px == 100.0
    assert ex.account().positions == {"BTC": 1.0}
    ex.market.mids["BTC"] = 110.0
    assert ex.account().equity == pytest.approx(1010.0)
    r = ex.send(_buy(is_buy=False, reduce_only=True, increase=False), 110.0, CI)
    assert r.ok
    acc = ex.account()
    assert acc.equity == pytest.approx(1010.0)
    assert acc.positions == {}


def test_sim_taxa(tmp_path):
    ex, _ = _sim(tmp_path, taxa=0.045)
    ex.send(_buy(), 100.0, CI)
    assert ex.account().equity == pytest.approx(1000 - 0.045)


def test_sim_slippage(tmp_path):
    ex, _ = _sim(tmp_path, slip=1.0)
    assert ex.send(_buy(), 100.0, CI).avg_px == pytest.approx(101.0)
    r = ex.send(_buy(sz=1.0, is_buy=False, reduce_only=True, increase=False), 100.0, CI)
    assert r.avg_px == pytest.approx(99.0)


def test_sim_reduce_only_nao_excede(tmp_path):
    ex, _ = _sim(tmp_path)
    ex.send(_buy(sz=1.0), 100.0, CI)
    r = ex.send(_buy(sz=5.0, is_buy=False, reduce_only=True, increase=False), 100.0, CI)
    assert r.filled_sz == 1.0
    assert ex.account().positions == {}
    r = ex.send(_buy(sz=1.0, is_buy=False, reduce_only=True, increase=False), 100.0, CI)
    assert r.filled_sz == 0.0


def test_sim_preco_medio(tmp_path):
    ex, store = _sim(tmp_path)
    ex.send(_buy(sz=1.0), 100.0, CI)
    ex.send(_buy(sz=1.0), 120.0, CI)
    assert store.load_sim()[1]["BTC"] == (2.0, pytest.approx(110.0))


def test_sim_persiste(tmp_path):
    ex, store = _sim(tmp_path, taxa=0.045)
    ex.send(_buy(), 100.0, CI)
    ex2 = SimExecutor(store, 5555.0, FakeMarket({"BTC": 100.0}), 0.0, 0.045)
    assert ex2.account().positions == {"BTC": 1.0}
    assert ex2.account().equity == pytest.approx(1000 - 0.045)


def test_sim_set_leverage(tmp_path):
    ex, _ = _sim(tmp_path)
    assert ex.set_leverage("BTC", 5, True) is True


def _settings(escrever_config, mode):
    env = {"MODE": mode}
    if mode != "simulacao":
        env.update(HL_ACCOUNT_ADDRESS="0x" + "b" * 40, HL_API_SECRET_KEY="0x" + "1" * 64)
    return load_settings(escrever_config(), env=env)


def test_live_recusa_simulacao(escrever_config):
    with pytest.raises(RuntimeError):
        make_live_executor(_settings(escrever_config, "simulacao"))


class FakeExchange:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def order(self, *args):
        self.calls.append(args)
        if self.exc:
            raise self.exc
        return self.resp

    def update_leverage(self, leverage, name, is_cross):
        self.calls.append(("lev", leverage, name, is_cross))
        if self.exc:
            raise self.exc
        return self.resp


def _live(exchange):
    return LiveExecutor(exchange, object(), "0x" + "b" * 40, 1.0)


def _filled(sz="0.5", px="100.1"):
    return {"status": "ok", "response": {"data": {"statuses": [
        {"filled": {"totalSz": sz, "avgPx": px, "oid": 1}}]}}}


def test_live_interpreta_filled():
    r = _live(FakeExchange(_filled())).send(_buy(0.5), 100.0, CI)
    assert (r.ok, r.filled_sz, r.avg_px) == (True, 0.5, 100.1)


def test_live_interpreta_erro():
    resp = {"status": "ok", "response": {"data": {"statuses": [
        {"error": "Insufficient margin to place order."}]}}}
    r = _live(FakeExchange(resp)).send(_buy(0.5), 100.0, CI)
    assert not r.ok and r.filled_sz == 0 and "Insufficient" in r.error


def test_live_status_nao_ok():
    r = _live(FakeExchange({"status": "err", "response": "boom"})).send(_buy(), 100.0, CI)
    assert not r.ok and r.filled_sz == 0


def test_live_excecao_rede():
    r = _live(FakeExchange(exc=ConnectionError("caiu"))).send(_buy(), 100.0, CI)
    assert not r.ok and r.filled_sz == 0 and "caiu" in r.error


def test_live_preco_ioc():
    ex = FakeExchange(_filled())
    _live(ex).send(_buy(0.5), 100.0, CI)
    coin, is_buy, sz, px, otype, ro = ex.calls[0]
    assert (coin, is_buy, sz, px, ro) == ("BTC", True, 0.5, 101.0, False)
    assert otype == {"limit": {"tif": "Ioc"}}


def test_live_preco_venda():
    ex = FakeExchange(_filled())
    _live(ex).send(_buy(0.5, is_buy=False, reduce_only=True, increase=False), 100.0, CI)
    assert ex.calls[0][3] == 99.0 and ex.calls[0][5] is True


def test_live_set_leverage():
    ex = FakeExchange({"status": "ok", "response": {"type": "default"}})
    assert _live(ex).set_leverage("BTC", 5, True) is True
    assert ex.calls[0] == ("lev", 5, "BTC", True)
    assert _live(FakeExchange({"status": "err", "response": "x"})).set_leverage("BTC", 5, True) is False
    assert _live(FakeExchange(exc=ConnectionError("x"))).set_leverage("BTC", 5, True) is False


class FakeInfo:
    def __init__(self, universe=None, state=None, mids=None, post=None,
                 abstraction="default", spot=None):
        self._u, self._s, self._m, self._p = universe, state, mids, post
        self._abs, self._spot = abstraction, spot
        self.abs_calls = 0
        self.spot_calls = 0

    def query_user_abstraction_state(self, user):
        self.abs_calls += 1
        if isinstance(self._abs, Exception):
            raise self._abs
        return self._abs

    def spot_user_state(self, address):
        self.spot_calls += 1
        return self._spot

    def meta(self):
        return {"universe": self._u}

    def all_mids(self):
        return self._m

    def user_state(self, address):
        return self._s

    def post(self, path, payload):
        return self._p


def test_live_account():
    state = {"marginSummary": {"accountValue": "123.5"},
             "assetPositions": [{"position": {"coin": "BTC", "szi": "-0.2"}}]}
    ex = LiveExecutor(FakeExchange(), FakeInfo(state=state), "0x" + "b" * 40, 1.0)
    acc = ex.account()
    assert acc.equity == 123.5 and acc.positions == {"BTC": -0.2}


def test_market_ignora_delistada():
    uni = [{"name": "BTC", "szDecimals": 5, "maxLeverage": 40},
           {"name": "OLD", "szDecimals": 1, "maxLeverage": 3, "isDelisted": True},
           {"name": "ISO", "szDecimals": 1, "maxLeverage": 3, "onlyIsolated": True}]
    m = MarketData(FakeInfo(universe=uni, mids={"BTC": "100.5"}))
    assert m.coin_info("OLD") is None and m.coin_info("XXX") is None
    assert m.coin_info("BTC") == CoinInfo("BTC", 5, 40, False)
    assert m.coin_info("ISO").only_isolated is True
    assert m.mid("BTC") is None
    m.refresh_mids()
    assert m.mid("BTC") == 100.5 and m.mid("ZZZ") is None


def test_leader_source():
    from hlbot.market import LeaderSource
    state = {"marginSummary": {"accountValue": "500"},
             "assetPositions": [{"position": {"coin": "ETH", "szi": "-2.5",
                                              "leverage": {"type": "cross", "value": 5}}}]}
    src = LeaderSource(FakeInfo(state=state, post={"leverage": {"type": "isolated", "value": 3}}))
    st = src.state("0xabc")
    assert st.equity == 500.0 and st.positions == {"ETH": -2.5}
    assert st.leverage == {"ETH": (5, True)}
    assert src.leverage("0xabc", "ETH") == (3, False)


def test_sim_short_pnl_e_virada(tmp_path):
    ex, _ = _sim(tmp_path)
    ex.send(_buy(sz=1.0, is_buy=False), 100.0, CI)  # short 1 @ 100
    assert ex.account().positions == {"BTC": -1.0}
    ex.market.mids["BTC"] = 90.0
    assert ex.account().equity == pytest.approx(1010.0)
    # compra 3 @ 90: fecha o short (+10) e abre long 2 @ 90
    r = ex.send(_buy(sz=3.0), 90.0, CI)
    assert r.ok and r.filled_sz == 3.0
    acc = ex.account()
    assert acc.positions == {"BTC": 2.0}
    assert acc.equity == pytest.approx(1010.0)
    assert ex.positions["BTC"] == (2.0, pytest.approx(90.0))
    ex.market.mids["BTC"] = 95.0
    assert ex.account().equity == pytest.approx(1020.0)


class _Capturar:
    def __init__(self, *args, **kwargs):
        _Capturar.chamadas.append(kwargs)


def test_live_clientes_com_timeout(escrever_config, monkeypatch):
    import hyperliquid.exchange
    import hyperliquid.info
    _Capturar.chamadas = []
    monkeypatch.setattr(hyperliquid.exchange, "Exchange", _Capturar)
    monkeypatch.setattr(hyperliquid.info, "Info", _Capturar)
    make_live_executor(_settings(escrever_config, "testnet"))
    assert len(_Capturar.chamadas) == 2
    assert all(k.get("timeout") == 10 for k in _Capturar.chamadas)


ADDR = "0x" + "b" * 40


def _perp(value, positions=(), margin=None):
    ms = {"accountValue": value}
    if margin is not None:
        ms["totalMarginUsed"] = margin
    return {"marginSummary": ms,
            "assetPositions": [{"position": {"coin": c, "szi": z}} for c, z in positions]}


def _spot(usdc="999.0"):
    bal = [{"coin": "HYPE", "total": "3.0", "hold": "0.0"}]
    if usdc is not None:
        bal.append({"coin": "USDC", "total": usdc, "hold": "0.0"})
    return {"balances": bal}


def test_account_equity_unificada():
    from hlbot.market import account_equity
    assert account_equity(_perp("0.0"), _spot("999.0"), "unifiedAccount") == 999.0


def test_account_equity_unificada_nao_conta_margem_em_dobro():
    # caso real da mainnet (2026-11-25): short de 0,2 HYPE com margem 2.3658; o USDC
    # spot (20.0149) já inclui essa margem, e o accountValue dos perps é margem + PnL
    # aberto. Somar os dois contava a margem duas vezes e disparou um stop falso.
    from hlbot.market import account_equity
    for abstracao in ("unifiedAccount", "PortfolioMargin"):
        assert account_equity(_perp("2.3658", margin="2.3658"), _spot("20.0149"),
                              abstracao) == pytest.approx(20.0149)
        # PnL aberto de +0,5 entra uma vez
        assert account_equity(_perp("2.8658", margin="2.3658"), _spot("20.0149"),
                              abstracao) == pytest.approx(20.5149)
    # posição fechada: o valor não muda de degrau
    assert account_equity(_perp("0.0", margin="0.0"), _spot("20.0149"),
                          "unifiedAccount") == pytest.approx(20.0149)


def test_account_equity_nao_unificada_ignora_spot():
    from hlbot.market import account_equity
    assert account_equity(_perp("123.5"), _spot("999.0"), "default") == 123.5
    assert account_equity(_perp("123.5"), _spot("999.0"), None) == 123.5


def test_account_equity_sem_usdc_so_perps():
    from hlbot.market import account_equity
    assert account_equity(_perp("10.0"), _spot(None), "unifiedAccount") == 10.0
    assert account_equity(_perp("10.0"), None, "unifiedAccount") == 10.0


def test_live_account_unificada():
    info = FakeInfo(state=_perp("0.0"), abstraction="unifiedAccount", spot=_spot("999.0"))
    acc = LiveExecutor(FakeExchange(), info, ADDR, 1.0).account()
    assert acc.equity == 999.0 and acc.positions == {}


def test_live_account_nao_unificada_nao_consulta_spot():
    info = FakeInfo(state=_perp("123.5"), abstraction="default", spot=_spot("999.0"))
    assert LiveExecutor(FakeExchange(), info, ADDR, 1.0).account().equity == 123.5
    assert info.spot_calls == 0


def test_leader_source_unificado():
    from hlbot.market import LeaderSource
    info = FakeInfo(state=_perp("50.0", [("ETH", "1.0")]), abstraction="unifiedAccount",
                    spot=_spot("949.0"))
    st = LeaderSource(info).state("0xabc")
    assert st.equity == 999.0 and st.positions == {"ETH": 1.0}


def test_falha_na_abstracao_sem_cache_levanta(caplog):
    import logging
    from hlbot.market import AbstractionUnavailable, LeaderSource
    info = FakeInfo(state=_perp("40.0"), abstraction=ConnectionError("caiu"),
                    spot=_spot("999.0"))
    ex = LiveExecutor(FakeExchange(), info, ADDR, 1.0)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(AbstractionUnavailable):
            ex.account()
    assert any(r.levelno == logging.WARNING and "abstração" in r.getMessage()
               for r in caplog.records)
    assert info.spot_calls == 0
    with pytest.raises(AbstractionUnavailable):
        ex.account()
    assert info.abs_calls == 2  # falha não fica em cache
    with pytest.raises(AbstractionUnavailable):
        LeaderSource(info).state("0xabc")


def test_falha_na_abstracao_com_cache_vencido_reusa():
    from hlbot.market import EquityReader
    agora = [1000.0]
    info = FakeInfo(state=_perp("0.0"), abstraction="unifiedAccount", spot=_spot("999.0"))
    reader = EquityReader(info, clock=lambda: agora[0])
    assert reader.equity(ADDR, _perp("0.0")) == 999.0
    agora[0] += 700
    info._abs = ConnectionError("caiu")
    assert reader.equity(ADDR, _perp("0.0")) == 999.0
    assert info.abs_calls == 2


def test_aviso_de_falha_limitado_por_10_min(caplog):
    import logging
    from hlbot.market import AbstractionUnavailable, EquityReader
    agora = [1000.0]
    info = FakeInfo(state=_perp("0.0"), abstraction=ConnectionError("caiu"))
    reader = EquityReader(info, clock=lambda: agora[0])

    def avisos():
        return sum(1 for r in caplog.records
                   if r.levelno == logging.WARNING and "abstração" in r.getMessage())
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            with pytest.raises(AbstractionUnavailable):
                reader.equity(ADDR, _perp("0.0"))
        assert avisos() == 1
        agora[0] += 601
        with pytest.raises(AbstractionUnavailable):
            reader.equity(ADDR, _perp("0.0"))
        assert avisos() == 2


def test_falha_no_spot_unificado_levanta():
    class SpotQuebrado(FakeInfo):
        def spot_user_state(self, address):
            raise ConnectionError("spot fora")
    info = SpotQuebrado(state=_perp("50.0"), abstraction="unifiedAccount")
    with pytest.raises(ConnectionError):
        LiveExecutor(FakeExchange(), info, ADDR, 1.0).account()


def test_abstracao_em_cache_por_10_min():
    from hlbot.market import EquityReader
    agora = [1000.0]
    info = FakeInfo(state=_perp("0.0"), abstraction="unifiedAccount", spot=_spot("999.0"))
    reader = EquityReader(info, clock=lambda: agora[0])
    assert reader.equity(ADDR, _perp("0.0")) == 999.0
    agora[0] += 599
    assert reader.equity(ADDR, _perp("0.0")) == 999.0
    assert info.abs_calls == 1
    agora[0] += 2
    reader.equity(ADDR, _perp("0.0"))
    assert info.abs_calls == 2

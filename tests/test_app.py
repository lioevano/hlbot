import logging
import queue
import sqlite3
from datetime import datetime, timezone

import pytest

from hlbot import app, logsetup
from hlbot.app import Bot
from hlbot.config import ConfigError, ExecConfig, Leader, RiskConfig, Settings
from hlbot.engine import Engine
from hlbot.executor import SimExecutor
from hlbot.feed import FeedRestarted, LeaderPosEvent
from hlbot.models import (AccountState, CoinInfo, Leg, LegState, LeaderState, OrderResult,
                          Source)
from hlbot.store import Store

ADDR_A = "0x" + "a" * 40
ADDR_B = "0x" + "b" * 40
AGORA = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
HOJE = "2026-11-24"


class FakeMarket:
    def __init__(self, prices=None, infos=None):
        self.prices = dict(prices or {"BTC": 100.0, "ETH": 50.0})
        self._mids = {}
        self.infos = infos or {"BTC": CoinInfo("BTC", 5, 40, False),
                               "ETH": CoinInfo("ETH", 4, 25, False)}

    def refresh_mids(self):
        self._mids = dict(self.prices)

    def mid(self, coin):
        return self._mids.get(coin)

    def coin_info(self, coin):
        return self.infos.get(coin)


class FakeLeaders:
    def __init__(self, states=None, lev=(20, True)):
        self.states = states or {}
        self.lev = lev
        self.lev_calls = []

    def state(self, address):
        s = self.states.get(address, LeaderState(10000.0, {}, {}))
        if isinstance(s, Exception):
            raise s
        return s

    def leverage(self, address, coin):
        self.lev_calls.append((address, coin))
        return self.lev


class FakeFeed:
    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


class FakeExecutor:
    """Executa tudo na hora; reject_increase recusa aumentos."""

    def __init__(self, positions=None, equity=1000.0, reject_increase=False):
        self.positions = dict(positions or {})
        self.equity = equity
        self.reject_increase = reject_increase
        self.sent = []
        self.lev = []
        self.fail_account = False
        self.fail_closes = 0

    def account(self):
        if self.fail_account:
            raise ConnectionError("rede fora")
        return AccountState(self.equity, dict(self.positions))

    def set_leverage(self, coin, leverage, is_cross):
        self.lev.append((coin, leverage, is_cross))
        return True

    def send(self, intent, mid, coin_info):
        self.sent.append(intent)
        if intent.increase and self.reject_increase:
            return OrderResult(False, 0.0, None, "rejeitada")
        if intent.reduce_only and self.fail_closes > 0:
            self.fail_closes -= 1
            return OrderResult(False, 0.0, None, "sem liquidez")
        sign = 1 if intent.is_buy else -1
        new = round(self.positions.get(intent.coin, 0.0) + sign * intent.sz, 9)
        if new == 0:
            self.positions.pop(intent.coin, None)
        else:
            self.positions[intent.coin] = new
        return OrderResult(True, intent.sz, mid, None)


class FakeQueue:
    def get(self, timeout=None):
        raise KeyboardInterrupt

    def get_nowait(self):
        raise queue.Empty


def settings(tmp_path, mode="simulacao", lideres=None, arredondar=0.0):
    return Settings(
        mode=mode,
        account_address=None,
        secret_key=None,
        lideres=lideres or (Leader("A", ADDR_A, 50.0),),
        risco=RiskConfig(5.0, 3.0, 5.0, frozenset(), frozenset()),
        execucao=ExecConfig(1.0, 10.0, 0.05, 0.045, arredondar),
        capital_simulacao_usd=1000.0,
        db_path=tmp_path / "t.db",
        log_dir=tmp_path / "logs",
    )


def make_bot(tmp_path, executor=None, leaders=None, market=None, mode="simulacao",
             lideres=None, store=None, input_fn=input, events=None, sleeps=None,
             arredondar=0.0):
    s = settings(tmp_path, mode, lideres, arredondar)
    store = store or Store(s.db_path)
    market = market or FakeMarket()
    if executor is None:
        executor = SimExecutor(store, 1000.0, market, 0.05, 0.045)
    engine = Engine(s.risco, s.lideres, store.load_legs())
    feed = FakeFeed()
    bot = Bot(s, store, engine, executor, market, leaders or FakeLeaders(), feed,
              clock=lambda: AGORA, input_fn=input_fn, events=events,
              sleep_fn=(sleeps.append if sleeps is not None else lambda s: None))
    return bot, store, executor, market, feed


def ws(coin, pos, leader="A"):
    return LeaderPosEvent(leader, coin, pos, Source.WS)


def test_fluxo_abre_e_fecha(tmp_path):
    bot, store, ex, market, feed = make_bot(tmp_path)
    bot.startup()
    assert feed.started == 1
    bot.handle(ws("BTC", 10.0))
    assert ex.account().positions == {"BTC": pytest.approx(0.5)}
    bot.handle(ws("BTC", 0.0))
    assert ex.account().positions == {}
    assert store.load_legs() == {}


def test_startup_entra_na_posicao_atual(tmp_path):
    leaders = FakeLeaders({ADDR_A: LeaderState(10000.0, {"BTC": 10.0}, {"BTC": (20, True)})})
    bot, store, ex, _, _ = make_bot(tmp_path, leaders=leaders)
    bot.startup()
    assert ex.account().positions == {"BTC": pytest.approx(0.5)}
    leg = store.load_legs()[("A", "BTC")]
    assert leg.reason is None and leg.ratio == pytest.approx(0.05)


def _lider_btc(pos):
    return FakeLeaders({ADDR_A: LeaderState(10000.0, {"BTC": pos}, {})})


def test_arredonda_entrada_pequena_para_o_minimo(tmp_path):
    leaders = _lider_btc(1.2)  # 1.2 × 0.05 = 0.06 BTC = US$6
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders, arredondar=5.0)
    bot.startup()
    assert ex.positions == {"BTC": pytest.approx(0.10102)}  # US$10 / 0,99 no limite
    enviadas = len(ex.sent)
    bot.reconcile()  # sobra acima do alvo: nada se mexe
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 1.4}, {})
    bot.handle(ws("BTC", 1.4))  # alvo 0.07 ainda abaixo do que já tem
    assert len(ex.sent) == enviadas
    leaders.states[ADDR_A] = LeaderState(10000.0, {}, {})
    bot.handle(ws("BTC", 0.0))
    assert ex.positions == {}


def test_sem_arredondamento_por_padrao_acumula(tmp_path):
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=_lider_btc(1.2))
    bot.startup()
    assert ex.positions == {} and ex.sent == []


def test_arredondamento_respeita_teto_da_moeda(tmp_path):
    # US$18 com fatia de 10%: teto de BTC = 5 × 10% × 18 = US$9 < US$10
    ex = FakeExecutor(equity=18.0)
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=_lider_btc(333.0),
                               lideres=(Leader("A", ADDR_A, 10.0),), arredondar=5.0)
    bot.startup()  # alvo 333 × 0.00018 = 0.06 BTC = US$6
    assert ex.positions == {} and ex.sent == []


def test_arredondamento_respeita_espaco_da_conta(tmp_path):
    # conta de US$1000 a 3x = US$3000; ETH já ocupa US$2997,50
    ex = FakeExecutor(positions={"ETH": 59.95})
    leaders = FakeLeaders({ADDR_A: LeaderState(10000.0, {"BTC": 1.2, "ETH": 1199.0}, {})})
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders, arredondar=5.0)
    bot.startup()
    assert "BTC" not in ex.positions


def test_stop_diario_fecha_e_marca(tmp_path):
    leaders = FakeLeaders()
    bot, store, ex, market, feed = make_bot(tmp_path, leaders=leaders)
    bot.startup()
    bot.handle(ws("BTC", 100.0))  # 5 BTC, notional 500
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 100.0}, {})
    assert ex.account().positions == {"BTC": pytest.approx(5.0)}
    market.prices["BTC"] = 89.0  # perda ~55 > 5% de 1000
    with pytest.raises(SystemExit) as e:
        bot.reconcile()
    assert e.value.code == 3
    assert ex.account().positions == {}
    assert store.get_state("stop_dia") == HOJE
    legs = store.load_legs()
    assert legs and all(l.ratio == 0 and l.reason == "stop"
                        for l in legs.values())
    assert feed.stopped == 1


def test_recusa_partida_apos_stop(tmp_path):
    bot, store, ex, _, feed = make_bot(tmp_path, executor=FakeExecutor())
    store.set_state("stop_dia", HOJE)
    with pytest.raises(SystemExit) as e:
        bot.startup()
    assert e.value.code == 2
    assert feed.started == 0


def test_mainnet_exige_confirmo(tmp_path):
    ex = FakeExecutor(positions={"ETH": 1.0})
    bot, _, _, _, feed = make_bot(tmp_path, executor=ex, mode="mainnet",
                                  input_fn=lambda prompt="": "sim")
    with pytest.raises(SystemExit) as e:
        bot.startup()
    assert e.value.code == 1
    assert ex.sent == [] and feed.started == 0


def test_mainnet_confirmo_segue(tmp_path):
    ex = FakeExecutor()
    bot, _, _, _, feed = make_bot(tmp_path, executor=ex, mode="mainnet",
                                  input_fn=lambda prompt="": "CONFIRMO")
    bot.startup()
    assert feed.started == 1


def test_aumento_rejeitado_nao_persegue(tmp_path):
    ex = FakeExecutor(reject_increase=True)
    leaders = FakeLeaders()
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    assert len(ex.sent) == 1 and ex.sent[0].increase
    assert bot.engine.target("BTC") == 0
    leg = store.load_legs()[("A", "BTC")]
    assert leg.ratio == 0 and leg.reason == "nao_executado"
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 10.0}, {})
    bot.reconcile()
    assert len(ex.sent) == 1


def test_posicao_orfa_e_fechada(tmp_path, caplog):
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    ex.positions["ETH"] = 1.0
    with caplog.at_level(logging.WARNING):
        bot.reconcile()
    assert len(ex.sent) == 1
    o = ex.sent[0]
    assert (o.coin, o.is_buy, o.sz, o.reduce_only) == ("ETH", False, 1.0, True)
    assert any("órfã" in r.getMessage() and r.levelno == logging.WARNING
               for r in caplog.records)


def test_falha_consulta_lider_nao_derruba(tmp_path):
    leaders = FakeLeaders({
        ADDR_A: LeaderState(10000.0, {"BTC": 10.0}, {}),
        ADDR_B: ConnectionError("rede fora"),
    })
    lideres = (Leader("A", ADDR_A, 50.0), Leader("B", ADDR_B, 30.0))
    bot, store, ex, _, feed = make_bot(tmp_path, executor=FakeExecutor(), leaders=leaders,
                                       lideres=lideres)
    bot.startup()
    assert feed.started == 1
    assert ex.positions == {"BTC": pytest.approx(0.5)}
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 10.0, "ETH": 5.0}, {})
    bot.reconcile()
    assert ex.positions["ETH"] == pytest.approx(0.25)


def test_ctrl_c_nao_fecha(tmp_path):
    s = settings(tmp_path)
    store = Store(s.db_path)
    store.save_leg(Leg("A", "BTC", LegState.SEGUINDO, 1, 0.05, 10.0))
    leaders = FakeLeaders({ADDR_A: LeaderState(10000.0, {"BTC": 10.0}, {})})
    ex = FakeExecutor(positions={"BTC": 0.5})
    bot, _, _, _, feed = make_bot(tmp_path, executor=ex, leaders=leaders, store=store,
                                  events=FakeQueue())
    bot.run()
    assert not any(o.reduce_only for o in ex.sent)
    assert ex.positions == {"BTC": 0.5}
    assert feed.stopped == 1
    with pytest.raises(sqlite3.ProgrammingError):
        store.get_state("x")


def test_alavancagem_definida_uma_vez(tmp_path):
    ex = FakeExecutor()
    leaders = FakeLeaders(lev=(20, True))
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    bot.handle(ws("BTC", 20.0))
    assert ex.positions == {"BTC": pytest.approx(1.0)}
    assert ex.lev == [("BTC", 5, True)]
    assert leaders.lev_calls == [(ADDR_A, "BTC")]


def test_alavancagem_redefinida_apos_zerar(tmp_path):
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    bot.handle(ws("BTC", 0.0))
    bot.handle(ws("BTC", 10.0))
    assert len(ex.lev) == 2


def test_perna_de_lider_removido_e_apagada(tmp_path):
    s = settings(tmp_path)
    store = Store(s.db_path)
    store.save_leg(Leg("Z", "BTC", LegState.SEGUINDO, 1, 0.05, 10.0))
    ex = FakeExecutor(positions={"BTC": 0.5})
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, store=store)
    bot.startup()
    assert store.load_legs() == {}
    assert ex.positions == {}


def test_sem_preco_nao_envia(tmp_path):
    ex = FakeExecutor()
    market = FakeMarket(prices={"BTC": 100.0})
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, market=market)
    bot.startup()
    ex.positions["ETH"] = 1.0  # sem mid de ETH
    bot.reconcile()
    assert ex.sent == []


def test_falha_conta_na_conferencia_nao_derruba(tmp_path):
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    ex.fail_account = True
    bot.reconcile()
    bot.handle(ws("BTC", 10.0))
    assert ex.sent == []


def test_feed_reiniciado_reconcilia(tmp_path):
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    ex.positions["ETH"] = 1.0
    bot.handle(FeedRestarted())
    assert ex.sent and ex.sent[0].coin == "ETH"


def test_main_config_invalida(monkeypatch, capsys):
    def boom(*a, **k):
        raise ConfigError("faltou algo")
    monkeypatch.setattr(app, "load_settings", boom)
    assert app.main() == 1
    assert "faltou algo" in capsys.readouterr().out


def test_log_nao_vaza_segredo(tmp_path, caplog):
    root = logging.getLogger()
    antes = list(root.handlers)
    try:
        logsetup.setup(tmp_path / "logs", ["deadbeef", ""])
        logging.getLogger("hlbot.teste").info("chave deadbeef")
        for h in root.handlers:
            h.flush()
        texto = (tmp_path / "logs" / "hlbot.log").read_text(encoding="utf-8")
        assert "***" in texto and "deadbeef" not in texto
        assert logging.getLogger("hyperliquid").level == logging.WARNING
        assert logging.getLogger("websocket").level == logging.WARNING
    finally:
        for h in list(root.handlers):
            if h not in antes:
                root.removeHandler(h)
                h.close()


def test_evento_na_fila_antes_da_conferencia_nao_vira_perdida(tmp_path):
    ex = FakeExecutor()
    leaders = FakeLeaders()
    events = queue.Queue()
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders, events=events)
    bot.startup()
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 10.0}, {})  # REST já vê o fill
    events.put(ws("BTC", 10.0))  # evento WS ainda na fila
    bot.reconcile()
    leg = store.load_legs()[("A", "BTC")]
    assert leg.state == LegState.SEGUINDO
    assert ex.positions == {"BTC": pytest.approx(0.5)}
    assert events.empty()


def test_aumento_na_fila_antes_da_conferencia_e_copiado(tmp_path):
    ex = FakeExecutor()
    leaders = FakeLeaders()
    events = queue.Queue()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders, events=events)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 20.0}, {})
    events.put(ws("BTC", 20.0))
    bot.reconcile()
    assert ex.positions == {"BTC": pytest.approx(1.0)}


def test_stop_repete_com_pausa_ate_zerar(tmp_path):
    ex = FakeExecutor()
    sleeps = []
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, sleeps=sleeps)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    ex.fail_closes = 2
    with pytest.raises(SystemExit) as e:
        bot.trigger_stop()
    assert e.value.code == 3
    assert ex.positions == {}
    closes = [o for o in ex.sent if o.reduce_only]
    assert len(closes) == 3
    assert len(sleeps) >= 2 and all(s == 2.0 for s in sleeps)
    assert store.get_state("stop_dia") == HOJE


# ---------- revisão final ----------


def _ctrl_c(_s):
    raise KeyboardInterrupt


def test_stop_interrompido_por_ctrl_c_grava_stop(tmp_path):
    ex = FakeExecutor()
    bot, store, _, _, feed = make_bot(tmp_path, executor=ex)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    ex.fail_closes = 10
    bot.sleep_fn = _ctrl_c
    with pytest.raises(SystemExit) as e:
        bot.trigger_stop()
    assert e.value.code == 3
    assert store.get_state("stop_dia") == HOJE
    legs = store.load_legs()
    assert legs and all(l.ratio == 0 and l.reason == "stop"
                        for l in legs.values())
    assert feed.stopped == 1


def test_stop_com_erro_ao_gravar_ordem_encerra(tmp_path):
    ex = FakeExecutor()
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    bot.handle(ws("BTC", 10.0))

    def boom(*a, **k):
        raise sqlite3.OperationalError("disco cheio")
    store.log_order = boom
    with pytest.raises(SystemExit) as e:
        bot.trigger_stop()
    assert e.value.code == 3
    assert store.get_state("stop_dia") == HOJE
    assert all(l.reason == "stop" for l in store.load_legs().values())


def test_rejeicao_de_b_nao_encolhe_a(tmp_path):
    ex = FakeExecutor()
    lideres = (Leader("A", ADDR_A, 50.0), Leader("B", ADDR_B, 30.0))
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, lideres=lideres)
    bot.startup()
    bot.handle(ws("BTC", 10.0, "A"))
    assert ex.positions == {"BTC": pytest.approx(0.5)}
    ex.reject_increase = True
    bot.handle(ws("BTC", 10.0, "B"))
    legs = store.load_legs()
    assert legs[("A", "BTC")].ratio == pytest.approx(0.05)
    assert legs[("B", "BTC")].ratio == 0
    assert legs[("B", "BTC")].reason == "nao_executado"
    bot.handle(ws("BTC", 0.0, "A"))
    assert ex.positions == {}


class LaggingExecutor(FakeExecutor):
    """A primeira leitura da conta depois de cada ordem devolve o estado antigo."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._velho = None

    def send(self, intent, mid, coin_info):
        self._velho = dict(self.positions)
        return super().send(intent, mid, coin_info)

    def account(self):
        if self._velho is not None:
            velho, self._velho = self._velho, None
            return AccountState(self.equity, velho)
        return super().account()


def test_conta_atrasada_apos_fill_nao_encolhe(tmp_path):
    ex = LaggingExecutor()
    leaders = FakeLeaders()
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders)
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    leg = store.load_legs()[("A", "BTC")]
    assert leg.state == LegState.SEGUINDO and leg.ratio == pytest.approx(0.05)
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 10.0}, {})
    bot.reconcile()
    assert ex.positions == {"BTC": pytest.approx(0.5)}
    assert not any(o.reduce_only for o in ex.sent)


def test_log_sdk_no_root_nao_vai_ao_arquivo(tmp_path):
    root = logging.getLogger()
    hl = logging.getLogger("hlbot")
    antes = list(root.handlers)
    niveis = (root.level, hl.level)
    try:
        logsetup.setup(tmp_path / "logs", [])
        assert root.level == logging.INFO
        logging.debug("payload-assinado")
        logging.info("on_message-root")
        logging.getLogger("hlbot.teste").debug("depuracao-hlbot")
        logging.warning("aviso-root")
        for h in root.handlers:
            h.flush()
        texto = (tmp_path / "logs" / "hlbot.log").read_text(encoding="utf-8")
        assert "payload-assinado" not in texto
        assert "on_message-root" not in texto
        assert "depuracao-hlbot" in texto
        assert "aviso-root" in texto
    finally:
        for h in list(root.handlers):
            if h not in antes:
                root.removeHandler(h)
                h.close()
        root.setLevel(niveis[0])
        hl.setLevel(niveis[1])


def test_main_clientes_info_com_timeout(tmp_path, monkeypatch):
    import hyperliquid.info
    import hlbot.executor
    import hlbot.feed
    chamadas = []

    class FakeInfo:
        def __init__(self, *a, **k):
            chamadas.append(k)

    s = settings(tmp_path)
    monkeypatch.setattr(app, "load_settings", lambda: s)
    monkeypatch.setattr(logsetup, "setup", lambda *a, **k: None)
    monkeypatch.setattr(hyperliquid.info, "Info", FakeInfo)
    monkeypatch.setattr(hlbot.executor, "make_executor", lambda *a: FakeExecutor())
    monkeypatch.setattr(hlbot.feed, "LeaderFeed", lambda *a, **k: FakeFeed())
    monkeypatch.setattr(Bot, "run", lambda self: self.store.close())
    assert app.main() == 0
    assert len(chamadas) == 2 and all(k.get("timeout") == 10 for k in chamadas)


@pytest.mark.parametrize("metodo", ["set_state", "save_leg"])
def test_stop_resiste_a_falha_de_gravacao(tmp_path, metodo):
    ex = FakeExecutor()
    bot, store, _, _, feed = make_bot(tmp_path, executor=ex)
    bot.startup()
    bot.handle(ws("BTC", 10.0))

    def boom(*a, **k):
        raise sqlite3.OperationalError("disco cheio")
    setattr(store, metodo, boom)
    with pytest.raises(SystemExit) as e:
        bot.trigger_stop()
    assert e.value.code == 3
    assert any(o.reduce_only for o in ex.sent)
    assert ex.positions == {}
    legs = bot.engine.all_legs()
    assert legs and all(l.ratio == 0 and l.reason == "stop" for l in legs)
    assert feed.stopped == 1


def test_stop_ref_retomada_no_mesmo_dia(tmp_path, caplog):
    ex = FakeExecutor(equity=960.0)
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex)
    store.set_state("stop_ref", f"{HOJE}|1000.0")
    with caplog.at_level(logging.INFO):
        bot.startup()
    assert bot.daily_stop.ref_equity == 1000.0
    assert any("Referência do stop diário retomada" in r.getMessage() for r in caplog.records)
    ex.equity = 950.0
    with pytest.raises(SystemExit) as e:
        bot.reconcile()
    assert e.value.code == 3


def test_stop_ref_de_outro_dia_ignorada(tmp_path):
    ex = FakeExecutor(equity=960.0)
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex)
    store.set_state("stop_ref", "2026-11-23|1000.0")
    bot.startup()
    assert bot.daily_stop.ref_equity == 960.0
    assert store.get_state("stop_ref") == f"{HOJE}|960.0"


def test_stop_ref_corrompida(tmp_path, caplog):
    ex = FakeExecutor(equity=960.0)
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex)
    store.set_state("stop_ref", "lixo")
    with caplog.at_level(logging.WARNING):
        bot.startup()
    assert bot.daily_stop.ref_equity == 960.0
    assert any(r.levelno == logging.WARNING and "stop_ref" in r.getMessage()
               for r in caplog.records)
    assert store.get_state("stop_ref") == f"{HOJE}|960.0"


def test_stop_ref_salva_na_virada_do_dia(tmp_path):
    ex = FakeExecutor(equity=1000.0)
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex)
    bot.startup()
    assert store.get_state("stop_ref") == f"{HOJE}|1000.0"
    bot.clock = lambda: datetime(2026, 11, 25, 0, 0, 1, tzinfo=timezone.utc)
    ex.equity = 990.0
    bot.reconcile()
    assert store.get_state("stop_ref") == "2026-11-25|990.0"


def test_stop_ref_falha_de_gravacao_nao_derruba(tmp_path):
    bot, store, _, _, _ = make_bot(tmp_path, executor=FakeExecutor())

    def boom(*a, **k):
        raise sqlite3.OperationalError("disco cheio")
    store.set_state = boom
    bot.startup()
    assert bot.daily_stop.ref_equity == 1000.0


@pytest.mark.parametrize("equity", [0.0, -5.0, float("nan"), None])
def test_partida_com_patrimonio_zero_aborta(tmp_path, caplog, equity):
    ex = FakeExecutor(positions={"ETH": 1.0}, equity=equity)
    bot, store, _, _, feed = make_bot(tmp_path, executor=ex)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as e:
        bot.startup()
    assert e.value.code == 1
    assert store.get_state("stop_dia") is None
    assert store.get_state("stop_ref") is None
    assert ex.sent == []
    assert feed.started == 0
    assert any(r.levelno == logging.ERROR and "Patrimônio da conta" in r.getMessage()
               for r in caplog.records)


def test_patrimonio_zero_durante_execucao_nao_dispara_stop(tmp_path, caplog):
    ex = FakeExecutor(equity=1000.0)
    bot, store, _, _, feed = make_bot(tmp_path, executor=ex)
    bot.startup()
    for ruim in (0.0, float("nan")):
        ex.equity = ruim
        with caplog.at_level(logging.WARNING):
            bot.reconcile()
        bot.handle(ws("BTC", 0.0))
    assert store.get_state("stop_dia") is None
    assert bot.daily_stop.ref_equity == 1000.0
    assert feed.stopped == 0
    assert any(r.levelno == logging.WARNING and "stop não avaliado" in r.getMessage()
               for r in caplog.records)


class _InfoSemAbstracao:
    def __init__(self, value="1000.0"):
        self.value = value

    def user_state(self, address):
        return {"marginSummary": {"accountValue": self.value}, "assetPositions": []}

    def query_user_abstraction_state(self, user):
        raise ConnectionError("abstração fora")

    def spot_user_state(self, address):
        raise AssertionError("não deveria consultar spot")


def test_falha_de_abstracao_do_lider_pula_so_ele(tmp_path):
    from hlbot.market import AbstractionUnavailable
    leaders = FakeLeaders({
        ADDR_A: LeaderState(10000.0, {"BTC": 10.0}, {}),
        ADDR_B: AbstractionUnavailable("abstração de B indisponível"),
    })
    lideres = (Leader("A", ADDR_A, 50.0), Leader("B", ADDR_B, 30.0))
    bot, store, _, _, feed = make_bot(tmp_path, executor=FakeExecutor(), leaders=leaders,
                                      lideres=lideres)
    bot.startup()
    assert feed.started == 1
    assert ("A", "BTC") in store.load_legs()
    assert "B" not in bot._leader_eq


def test_partida_com_falha_de_abstracao_da_conta_sai_1(tmp_path):
    from hlbot.executor import LiveExecutor
    ex = LiveExecutor(object(), _InfoSemAbstracao(), ADDR_B, 1.0)
    bot, store, _, _, feed = make_bot(tmp_path, executor=ex)
    with pytest.raises(SystemExit) as e:
        bot.startup()
    assert e.value.code == 1
    assert store.get_state("stop_ref") is None and store.get_state("stop_dia") is None
    assert feed.started == 0


# ---------- comando fechar ----------


def test_fechar_com_confirmacao_zera_conta_e_pernas(tmp_path, capsys):
    ex = FakeExecutor()
    respostas = []
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex,
                                   input_fn=lambda p: respostas.append(p) or "FECHAR")
    bot.startup()
    bot.handle(ws("BTC", 10.0))
    ex.positions["ETH"] = -2.0
    assert bot.fechar() == 0
    assert ex.positions == {}
    assert respostas and "2 posição" in respostas[0]
    closes = [o for o in ex.sent if o.reduce_only]
    assert {o.coin for o in closes} == {"BTC", "ETH"}
    assert next(o for o in closes if o.coin == "ETH").is_buy
    store2 = Store(tmp_path / "t.db")
    legs = store2.load_legs()
    assert legs and all(l.ratio == 0 and l.reason == "fechar"
                        for l in legs.values())
    store2.close()
    assert "Conta zerada" in capsys.readouterr().out


def test_fechar_sem_confirmacao_nao_envia(tmp_path, capsys):
    ex = FakeExecutor({"BTC": 1.0})
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, input_fn=lambda p: "nao")
    assert bot.fechar() == 1
    assert ex.sent == [] and ex.positions == {"BTC": 1.0}
    assert "Cancelado" in capsys.readouterr().out


def test_fechar_sem_posicoes_nao_pergunta(tmp_path, capsys):
    def nao_pergunte(p):
        raise AssertionError("não deveria perguntar")
    ex = FakeExecutor()
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, input_fn=nao_pergunte)
    assert bot.fechar() == 0
    assert ex.sent == []
    assert "Nenhuma posição" in capsys.readouterr().out


def test_fechar_que_nao_zera_retorna_erro(tmp_path):
    ex = FakeExecutor({"BTC": 1.0})
    ex.fail_closes = 100
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, input_fn=lambda p: "FECHAR")
    assert bot.fechar() == 1
    assert ex.positions == {"BTC": 1.0}
    assert len([o for o in ex.sent if o.reduce_only]) == app.STOP_RODADAS


def test_fechar_conta_ilegivel_retorna_erro(tmp_path):
    ex = FakeExecutor({"BTC": 1.0})
    ex.fail_account = True
    bot, _, _, _, _ = make_bot(tmp_path, executor=ex, input_fn=lambda p: "FECHAR")
    assert bot.fechar() == 1
    assert ex.sent == []


def test_main_argumento_desconhecido(capsys):
    assert app.main(["fecha"]) == 1
    assert "Uso:" in capsys.readouterr().out


def test_main_fechar_chama_comando(tmp_path, monkeypatch):
    import hyperliquid.info
    import hlbot.executor
    import hlbot.feed

    s = settings(tmp_path)
    monkeypatch.setattr(app, "load_settings", lambda: s)
    monkeypatch.setattr(logsetup, "setup", lambda *a, **k: None)
    monkeypatch.setattr(hyperliquid.info, "Info", lambda *a, **k: None)
    monkeypatch.setattr(hlbot.executor, "make_executor", lambda *a: FakeExecutor())
    monkeypatch.setattr(hlbot.feed, "LeaderFeed", lambda *a, **k: FakeFeed())
    monkeypatch.setattr(Bot, "run", lambda self: pytest.fail("não deveria rodar o bot"))
    monkeypatch.setattr(Bot, "fechar", lambda self: 7)
    assert app.main(["fechar"]) == 7


# ---------- delta sem zerar ----------


def test_entrada_e_reducao_proporcional(tmp_path):
    leaders = FakeLeaders({ADDR_A: LeaderState(10000.0, {"BTC": 10.0}, {})})
    ex = FakeExecutor()
    bot, store, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders)
    bot.startup()
    assert ex.positions == {"BTC": pytest.approx(0.5)}
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 30.0}, {})
    bot.handle(ws("BTC", 30.0))  # +20 × 0.05 = 1.0
    assert ex.positions == {"BTC": pytest.approx(1.5)}
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 15.0}, {})
    bot.handle(ws("BTC", 15.0))  # líder vendeu metade
    assert ex.positions == {"BTC": pytest.approx(0.75)}
    bot.reconcile()
    assert ex.positions == {"BTC": pytest.approx(0.75)}


def test_apos_stop_novo_dia_entra_na_posicao_atual(tmp_path):
    leaders = FakeLeaders()
    ex = FakeExecutor()
    bot, store, _, market, _ = make_bot(tmp_path, executor=ex, leaders=leaders)
    bot.startup()
    bot.handle(ws("BTC", 100.0))
    leaders.states[ADDR_A] = LeaderState(10000.0, {"BTC": 100.0}, {})
    with pytest.raises(SystemExit):
        bot.trigger_stop()
    assert ex.positions == {}
    # dia seguinte: mesmo banco, líder ainda posicionado → entra na posição atual
    store2 = Store(tmp_path / "t.db")
    bot2, _, _, _, _ = make_bot(tmp_path, executor=ex, leaders=leaders, store=store2,
                                market=market)
    bot2.clock = lambda: datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    bot2.startup()
    assert ex.positions == {"BTC": pytest.approx(5.0)}


def test_sem_metadados_avisa_uma_vez_por_moeda(tmp_path, caplog):
    market = FakeMarket(infos={"BTC": CoinInfo("BTC", 5, 40, False)})
    bot, _, _, _, _ = make_bot(tmp_path, executor=FakeExecutor(), market=market)
    bot.startup()
    with caplog.at_level(logging.DEBUG, logger="hlbot.app"):
        for _ in range(3):
            bot.sync_coin("ETH")
    avisos = [r for r in caplog.records if "Sem metadados para ETH" in r.getMessage()]
    assert [r.levelno for r in avisos] == [logging.WARNING, logging.DEBUG, logging.DEBUG]


def test_main_lideres_chama_comando(monkeypatch):
    import hlbot.lideres
    chamado = []
    monkeypatch.setattr(hlbot.lideres, "atualizar", lambda: chamado.append(1) or 0)
    assert app.main(["lideres"]) == 0 and chamado == [1]

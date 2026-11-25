import queue
import time

from hlbot.config import Leader
from hlbot.feed import FeedRestarted, LeaderFeed, LeaderPosEvent, parse_fills_message
from hlbot.models import Source

ADDR = "0xabc0000000000000000000000000000000000001"
MAP = {ADDR: "alfa"}


def fill(coin="BTC", side="B", sz="0.5", start="1.0", tid=1):
    return {"coin": coin, "side": side, "sz": sz, "startPosition": start, "tid": tid}


def msg(fills, snap=False, user=ADDR):
    d = {"user": user, "fills": fills}
    if snap:
        d["isSnapshot"] = True
    return {"channel": "userFills", "data": d}


def test_parse_snapshot_ignorado():
    assert parse_fills_message(msg([fill()], snap=True), MAP) == []


def test_parse_compra_venda():
    ev = parse_fills_message(msg([fill(side="A", sz="0.5", start="1.0")]), MAP)
    assert ev == [LeaderPosEvent("alfa", "BTC", 0.5, Source.WS)]
    ev = parse_fills_message(msg([fill(side="B", sz="0.5", start="1.0")]), MAP)
    assert ev[0].new_pos == 1.5


def test_parse_ultimo_fill_por_moeda():
    fills = [fill(tid=2, start="1.5", sz="0.5"), fill(tid=1, start="1.0", sz="0.5")]
    ev = parse_fills_message(msg(fills), MAP)
    assert len(ev) == 1 and ev[0].new_pos == 2.0


def test_parse_ignora_spot_e_hip3():
    fills = [fill(coin="@107"), fill(coin="PURR/USDC"), fill(coin="xyz:TSLA")]
    assert parse_fills_message(msg(fills), MAP) == []


def test_parse_endereco_maiusculo():
    up = "0xABC0000000000000000000000000000000000001"
    assert len(parse_fills_message(msg([fill()], user=up), MAP)) == 1


def test_parse_endereco_desconhecido():
    assert parse_fills_message(msg([fill()], user="0xdead"), MAP) == []


class FakeWS:
    def __init__(self, alive):
        self.alive = alive

    def is_alive(self):
        return self.alive


class FakeInfo:
    def __init__(self, alive=True):
        self.ws_manager = FakeWS(alive)
        self.subs = []
        self.disconnected = False

    def subscribe(self, sub, cb):
        self.subs.append((sub, cb))
        return len(self.subs)

    def disconnect_websocket(self):
        self.disconnected = True
        raise RuntimeError("ignorado")


def test_reconecta_quando_thread_morre():
    infos = [FakeInfo(alive=False), FakeInfo(alive=True)]
    calls = []

    def factory():
        i = infos[len(calls)]
        calls.append(i)
        return i

    q = queue.Queue()
    feed = LeaderFeed([Leader("alfa", ADDR, 50.0)], q, info_factory=factory,
                      check_s=0.01, backoff_base_s=0.001)
    feed.start()
    try:
        ev = q.get(timeout=1.5)
        assert isinstance(ev, FeedRestarted)
        assert len(calls) == 2
        assert infos[0].disconnected
        assert infos[1].subs[0][0] == {"type": "userFills", "user": ADDR}
        # callback põe eventos na fila
        infos[1].subs[0][1](msg([fill()]))
        assert q.get(timeout=1).new_pos == 1.5
        # callback nunca levanta
        infos[1].subs[0][1](None)
    finally:
        t0 = time.time()
        feed.stop()
        assert time.time() - t0 < 1


def test_feed_info_padrao_com_timeout(monkeypatch):
    import hlbot.feed
    chamadas = []
    monkeypatch.setattr(hlbot.feed, "Info", lambda *a, **k: chamadas.append(k))
    f = LeaderFeed([Leader("alfa", ADDR, 10.0)], queue.Queue())
    f._factory()
    assert chamadas and chamadas[0].get("timeout") == 10

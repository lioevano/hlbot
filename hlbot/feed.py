"""Feed de fills dos líderes por WebSocket (userFills) com reconexão."""
import logging
import queue
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from hyperliquid.info import Info
from hyperliquid.utils.constants import MAINNET_API_URL

from hlbot.config import HTTP_TIMEOUT_S, Leader
from hlbot.models import Source

log = logging.getLogger("hlbot.feed")

BACKOFF_MAX_S = 60.0


@dataclass(frozen=True)
class LeaderPosEvent:
    leader: str
    coin: str
    new_pos: float
    source: Source


@dataclass(frozen=True)
class FeedRestarted:
    pass


def parse_fills_message(msg: dict, address_to_name: dict[str, str]) -> list[LeaderPosEvent]:
    """Converte uma mensagem userFills em eventos de posição do líder."""
    data = msg.get("data") or {}
    if data.get("isSnapshot"):
        return []
    mapa = {k.lower(): v for k, v in address_to_name.items()}
    nome = mapa.get(str(data.get("user", "")).lower())
    if nome is None:
        return []
    ultimo: dict[str, dict] = {}
    for f in data.get("fills") or []:
        coin = f["coin"]
        if ":" in coin or coin.startswith("@") or "/" in coin:
            continue
        atual = ultimo.get(coin)
        if atual is None or int(f["tid"]) > int(atual["tid"]):
            ultimo[coin] = f
    eventos = []
    for coin, f in ultimo.items():
        sz = float(f["sz"])
        pos = float(f["startPosition"]) + (sz if f["side"] == "B" else -sz)
        eventos.append(LeaderPosEvent(nome, coin, pos, Source.WS))
    return eventos


class LeaderFeed:
    def __init__(self, leaders: Sequence[Leader], out: queue.Queue,
                 info_factory: Callable[[], Info] | None = None,
                 check_s: float = 5.0, backoff_base_s: float = 1.0):
        self._leaders = list(leaders)
        self._out = out
        self._factory = info_factory or (lambda: Info(MAINNET_API_URL, skip_ws=False,
                                                             timeout=HTTP_TIMEOUT_S))
        self._check_s = check_s
        self._backoff_base = backoff_base_s
        self._names = {l.endereco.lower(): l.nome for l in self._leaders}
        self._info = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _on_message(self, msg) -> None:
        # Roda na thread do SDK: só interpreta e enfileira, nunca levanta.
        try:
            for ev in parse_fills_message(msg, self._names):
                self._out.put(ev)
        except Exception:
            log.exception("Erro ao processar mensagem do feed")

    def _connect(self) -> None:
        info = self._factory()
        self._info = info
        for l in self._leaders:
            info.subscribe({"type": "userFills", "user": l.endereco}, self._on_message)

    def _disconnect(self) -> None:
        info, self._info = self._info, None
        if info is None:
            return
        try:
            info.disconnect_websocket()
        except Exception:
            pass

    def start(self) -> None:
        self._stop.clear()
        self._connect()
        log.info("Feed iniciado com %d líder(es)", len(self._leaders))
        self._thread = threading.Thread(target=self._watch, name="feed-watchdog", daemon=True)
        self._thread.start()

    def _alive(self) -> bool:
        ws = getattr(self._info, "ws_manager", None)
        return ws is not None and ws.is_alive()

    def _watch(self) -> None:
        backoff = self._backoff_base
        while not self._stop.wait(self._check_s):
            try:
                if self._alive():
                    continue
                log.warning("WebSocket caiu; reconectando")
                self._disconnect()
                self._connect()
                self._out.put(FeedRestarted())
                log.info("Feed reconectado")
                backoff = self._backoff_base
            except Exception:
                log.exception("Falha ao reconectar; nova tentativa em %.1fs", backoff)
                self._disconnect()
                if self._stop.wait(backoff):
                    return
                backoff = min(backoff * 2, BACKOFF_MAX_S)

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5)
        self._disconnect()

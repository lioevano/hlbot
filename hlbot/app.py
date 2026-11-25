"""Bot: partida, loop principal, sincronização, conferência e stop diário."""
from __future__ import annotations

import logging
import math
import queue
import time
from datetime import datetime, timezone
from typing import Callable

from hlbot import logsetup
from hlbot.config import HTTP_TIMEOUT_S, ConfigError, Leader, Settings, load_settings
from hlbot.engine import Ctx, Engine, plan_order
from hlbot.feed import FeedRestarted, LeaderPosEvent
from hlbot.models import AccountState, Decision, LegState, OrderIntent, Source
from hlbot.risk import DailyStop
from hlbot.rounding import round_size
from hlbot.store import Store

log = logging.getLogger("hlbot.app")

STOP_RODADAS = 5
STOP_PAUSA_S = 2.0


def _perp_principal(coin: str) -> bool:
    return ":" not in coin and not coin.startswith("@") and "/" not in coin


def _equity_valida(equity) -> bool:
    return isinstance(equity, (int, float)) and math.isfinite(equity) and equity > 0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Bot:
    def __init__(self, settings: Settings, store: Store, engine: Engine, executor, market,
                 leaders_src, feed, clock: Callable[[], datetime] = _utc_now,
                 input_fn: Callable[[str], str] = input,
                 events: queue.Queue | None = None,
                 sleep_fn: Callable[[float], None] = time.sleep):
        self.settings = settings
        self.store = store
        self.engine = engine
        self.executor = executor
        self.market = market
        self.leaders_src = leaders_src
        self.feed = feed
        self.clock = clock
        self.input_fn = input_fn
        self.events = events if events is not None else queue.Queue()
        self.sleep_fn = sleep_fn
        self._reconciling = False
        self.daily_stop = DailyStop(settings.risco.stop_diario_pct)
        self._leaders: dict[str, Leader] = {l.nome: l for l in settings.lideres}
        self._leader_eq: dict[str, float] = {}
        self._lev_set: dict[str, tuple[int, bool]] = {}
        self._sem_dados_avisado: set[tuple[str, str]] = set()
        self._entradas: set[str] = set()

    # ---------- utilidades ----------

    def _hoje(self) -> str:
        return self.clock().astimezone(timezone.utc).date().isoformat()

    def _persist(self, decisions: list[Decision] = ()) -> None:
        for d in decisions:
            self.store.log_decision(d)
            log.info("Decisão %s/%s: %s (%s) %s", d.leader, d.coin, d.action, d.reason,
                     d.detail)
        for leg in self.engine.dirty_legs():
            self.store.save_leg(leg)
        for leader, coin in self.engine.removed_legs():
            self.store.delete_leg(leader, coin)

    def _account(self, onde: str) -> AccountState | None:
        try:
            return self.executor.account()
        except Exception:  # noqa: BLE001 - rede
            log.exception("Falha ao consultar a conta (%s); pulando", onde)
            return None

    def _refresh_mids(self, onde: str) -> bool:
        try:
            self.market.refresh_mids()
            return True
        except Exception:  # noqa: BLE001 - rede
            log.exception("Falha ao atualizar preços (%s); pulando", onde)
            return False

    def _coin_info(self, coin: str):
        try:
            return self.market.coin_info(coin)
        except Exception:  # noqa: BLE001 - rede
            log.exception("Falha ao consultar metadados de %s", coin)
            return None

    def _total_notional(self) -> float:
        total = 0.0
        for c in self.engine.coins():
            mid = self.market.mid(c)
            if mid is not None:
                total += abs(self.engine.target(c) * mid)
        return total

    def _ctx(self, coin: str, account_equity: float, leader_equity: float) -> Ctx:
        return Ctx(
            account_equity=account_equity,
            leader_equity=leader_equity,
            px=self.market.mid(coin) or 0.0,
            coin_info=self._coin_info(coin),
            total_notional_now=self._total_notional(),
        )

    def _apply(self, leader: str, coin: str, new_pos: float, source: Source,
               account_equity: float, leader_equity: float) -> None:
        old = next((l.leader_pos for l in self.engine.legs_for(coin) if l.leader == leader),
                   0.0)
        if old != new_pos:
            self.store.log_leader_event(leader, coin, old, new_pos, source)
        ctx = self._ctx(coin, account_equity, leader_equity)
        decisions = self.engine.on_leader_change(leader, coin, new_pos, source, ctx)
        if any(d.action == "seguir" for d in decisions):
            # entrada na posição atual: a conferência pode comprar esta moeda
            self._entradas.add(coin)
        self._persist(decisions)

    def _sync_leaders(self, source: Source, account_equity: float) -> None:
        """Lê o estado de cada líder e aplica as mudanças (falha num líder → pula ele)."""
        for nome, leader in self._leaders.items():
            if source == Source.RECONCILE:
                # eventos WS já na fila valem antes do REST (senão viram "perdida")
                self._drain()
            try:
                st = self.leaders_src.state(leader.endereco)
            except Exception:  # noqa: BLE001 - rede
                log.exception("Falha ao consultar o líder %s; pulando", nome)
                continue
            self._leader_eq[nome] = st.equity
            positions = {c: p for c, p in st.positions.items() if _perp_principal(c)}
            for coin, pos in positions.items():
                self._apply(nome, coin, pos, source, account_equity, st.equity)
            for leg in self.engine.all_legs():
                if leg.leader == nome and leg.coin not in positions:
                    self._apply(nome, leg.coin, 0.0, source, account_equity, st.equity)

    # ---------- partida ----------

    def _resumo(self) -> str:
        s = self.settings
        r = s.risco
        linhas = [f"Modo: {s.mode} | conta: {s.account_address}", "Líderes:"]
        linhas += [f"  - {l.nome} ({l.endereco}): fatia {l.fatia_pct:g}%" for l in s.lideres]
        linhas.append(
            f"Travas: teto moeda {r.teto_alavancagem_moeda:g}x, teto conta "
            f"{r.teto_alavancagem_conta:g}x, stop diário {r.stop_diario_pct:g}%, "
            f"slippage {s.execucao.slippage_max_pct:g}%")
        if r.moedas_permitidas:
            linhas.append(f"Moedas permitidas: {', '.join(sorted(r.moedas_permitidas))}")
        if r.moedas_bloqueadas:
            linhas.append(f"Moedas bloqueadas: {', '.join(sorted(r.moedas_bloqueadas))}")
        return "\n".join(linhas)

    def _load_stop_ref(self) -> float | None:
        """Referência do stop gravada para hoje (UTC), ou None se ausente/de outro dia/inválida."""
        try:
            raw = self.store.get_state("stop_ref")
        except Exception:  # noqa: BLE001 - banco
            log.exception("Falha ao ler stop_ref; usando o patrimônio atual")
            return None
        if raw is None:
            return None
        try:
            dia, valor = raw.split("|", 1)
            ref = float(valor)
            if not math.isfinite(ref) or ref <= 0:
                raise ValueError(valor)
        except ValueError:
            log.warning("stop_ref corrompido (%r); ignorando", raw)
            return None
        return ref if dia == self._hoje() else None

    def _save_stop_ref(self) -> None:
        try:
            self.store.set_state(
                "stop_ref", f"{self.daily_stop.day.isoformat()}|{self.daily_stop.ref_equity!r}")
        except Exception:  # noqa: BLE001 - banco
            log.exception("Falha ao gravar stop_ref")

    def _start_daily_stop(self, equity: float) -> None:
        ref = self._load_stop_ref()
        if ref is not None:
            self.daily_stop.start(ref, self.clock())
            log.info("Referência do stop diário retomada: %.2f (%s)", ref, self._hoje())
            return
        self.daily_stop.start(equity, self.clock())
        self._save_stop_ref()
        log.info("Patrimônio de referência do dia: %.2f", equity)

    def _stop_update(self, equity: float) -> bool:
        if not _equity_valida(equity):
            log.warning("Leitura de patrimônio inválida (%r); stop não avaliado", equity)
            return False
        dia = self.daily_stop.day
        disparou = self.daily_stop.update(equity, self.clock())
        if self.daily_stop.day != dia:
            self._save_stop_ref()
        return disparou

    def _exigir_equity(self, account: AccountState) -> None:
        if not _equity_valida(account.equity):
            log.error("Patrimônio da conta é 0 ou ilegível na rede %s (%r); deposite USDC "
                      "ou confira HL_ACCOUNT_ADDRESS", self.settings.mode, account.equity)
            raise SystemExit(1)

    def startup(self) -> None:
        if self.store.get_state("stop_dia") == self._hoje():
            log.error("Stop diário já disparou hoje; tente amanhã (UTC)")
            raise SystemExit(2)

        if self.settings.mode == "mainnet":
            print(self._resumo())
            resposta = self.input_fn("MAINNET: ordens reais. Digite CONFIRMO para continuar: ")
            if resposta != "CONFIRMO":
                log.error("Partida cancelada: confirmação não recebida")
                raise SystemExit(1)

        for leg in self.engine.all_legs():
            if leg.leader not in self._leaders:
                log.warning("Perna %s/%s de líder fora da configuração; apagando",
                            leg.leader, leg.coin)
                self.engine.drop_leg(leg.leader, leg.coin)
        self._persist()

        if not self._refresh_mids("partida"):
            raise SystemExit(1)
        account = self._account("partida")
        if account is None:
            log.error("Não foi possível consultar a conta na partida; tente de novo")
            raise SystemExit(1)
        self._exigir_equity(account)

        self._sync_leaders(Source.STARTUP, account.equity)
        final = self.reconcile_account()
        if final is None:
            log.error("Não foi possível consultar a conta na partida; tente de novo")
            raise SystemExit(1)
        self._exigir_equity(final)
        self._start_daily_stop(final.equity)
        self.feed.start()
        log.info("Bot iniciado (modo %s)", self.settings.mode)

    # ---------- eventos ----------

    def handle(self, event) -> None:
        if isinstance(event, FeedRestarted):
            log.info("Feed reconectado; conferindo tudo")
            self.reconcile()
            return
        if not isinstance(event, LeaderPosEvent):
            log.warning("Evento desconhecido: %r", event)
            return
        leader = self._leaders.get(event.leader)
        if leader is None or not _perp_principal(event.coin):
            log.warning("Evento ignorado: %s/%s", event.leader, event.coin)
            return
        if not self._refresh_mids("evento"):
            return
        account = self._account("evento")
        if account is None:
            return
        leader_eq = self._leader_eq.get(event.leader)
        if leader_eq is None:
            try:
                leader_eq = self.leaders_src.state(leader.endereco).equity
            except Exception:  # noqa: BLE001 - rede
                log.exception("Falha ao consultar o líder %s; evento pulado", event.leader)
                return
            self._leader_eq[event.leader] = leader_eq
        log.info("Líder %s: %s -> %g", event.leader, event.coin, event.new_pos)
        self._apply(event.leader, event.coin, event.new_pos, event.source, account.equity,
                    leader_eq)
        self.sync_coin(event.coin, allow_increase=True, leader=event.leader)
        after = self._account("stop diário")
        if after is not None and self._stop_update(after.equity):
            self.trigger_stop()

    # ---------- sincronização ----------

    def _set_leverage(self, coin: str, info) -> None:
        legs = [l for l in self.engine.legs_for(coin) if l.state == LegState.SEGUINDO]
        if not legs:
            return
        leader = self._leaders.get(legs[0].leader)
        lev = self.leaders_src.leverage(leader.endereco, coin) if leader else None
        teto = int(self.settings.risco.teto_alavancagem_moeda)
        if lev is None:
            log.warning("Alavancagem do líder em %s desconhecida; usando o teto", coin)
            lev = (teto, True)
        valor = max(1, min(lev[0], teto, info.max_leverage))
        cross = lev[1] and not info.only_isolated
        if self.executor.set_leverage(coin, valor, cross):
            self._lev_set[coin] = (valor, cross)
            log.info("Alavancagem %s: %dx (%s)", coin, valor, "cross" if cross else "isolada")
        else:
            log.warning("Não foi possível ajustar a alavancagem de %s", coin)

    def _teto_arredondar(self, coin: str, account: AccountState) -> float:
        """Maior notional que a moeda pode ter depois de um arredondamento: teto da
        moeda (soma das fatias dos líderes copiados nela) e espaço da conta (posições
        reais das outras moedas)."""
        eq = account.equity
        if not (eq > 0 and math.isfinite(eq)):
            return 0.0
        r = self.settings.risco
        fatias = sum(self._leaders[l.leader].fatia_pct for l in self.engine.legs_for(coin)
                     if l.state == LegState.SEGUINDO and l.ratio > 0 and l.leader in self._leaders)
        teto_moeda = r.teto_alavancagem_moeda * fatias / 100 * eq
        outras = 0.0
        for c, pos in account.positions.items():
            if c == coin:
                continue
            px = self.market.mid(c)
            if px is None:
                return 0.0  # sem preço não dá para medir o espaço: não arredonda
            outras += abs(pos * px)
        return max(0.0, min(teto_moeda, r.teto_alavancagem_conta * eq - outras))

    def sync_coin(self, coin: str, account: AccountState | None = None,
                  allow_increase: bool = True, leader: str | None = None) -> None:
        """Leva a posição real ao alvo. Aumentos só no caminho do evento (allow_increase).

        `leader`: líder do evento que disparou a sincronização; um aumento não
        executado encolhe só a perna dele.
        """
        info = self._coin_info(coin)
        mid = self.market.mid(coin)
        if info is None or mid is None:
            falta = "metadados" if info is None else "preço"
            # moeda que não existe na rede de execução (comum na testnet): avisa uma vez
            nivel = logging.DEBUG if (falta, coin) in self._sem_dados_avisado else logging.WARNING
            self._sem_dados_avisado.add((falta, coin))
            log.log(nivel, "Sem %s para %s na rede %s; sincronização adiada (próximos "
                    "avisos só no nível DEBUG)", falta, coin, self.settings.mode)
            return
        for _ in range(2):  # 2ª volta: reabertura depois de fechar lado oposto
            if account is None:
                account = self._account(f"sincronizar {coin}")
                if account is None:
                    return
            actual = account.positions.get(coin, 0.0)
            target = self.engine.target(coin)
            ex = self.settings.execucao
            intent = plan_order(coin, target, actual, mid, info.sz_decimals,
                                arredondar_min=ex.arredondar_min_usd,
                                max_notional=self._teto_arredondar(coin, account),
                                slip=ex.slippage_max_pct / 100)
            if (intent is not None and intent.increase
                    and intent.sz > abs(target - actual) + 1e-12):
                log.info("%s: aumento de US$%.2f arredondado para o mínimo (%g, US$%.2f)",
                         coin, abs(target - actual) * mid, intent.sz, intent.sz * mid)
            if intent is None:
                if target == 0 and actual == 0:
                    self._lev_set.pop(coin, None)
                return
            if intent.increase and not allow_increase:
                log.warning("%s: alvo %g acima da posição %g na conferência; não persegue",
                            coin, target, actual)
                self._persist(self.engine.shrink_to_actual(coin, actual))
                return
            if intent.increase and coin not in self._lev_set:
                self._set_leverage(coin, info)
            result = self.executor.send(intent, mid, info)
            self.store.log_order(intent, result, mid)
            log.info("Ordem %s %s %g%s: %s, executado %g%s", coin,
                     "compra" if intent.is_buy else "venda", intent.sz,
                     " (reduce-only)" if intent.reduce_only else "",
                     "ok" if result.ok else "falhou", result.filled_sz,
                     f" ({result.error})" if result.error else "")
            account = self._account(f"após ordem {coin}")
            if account is None and not intent.increase:
                return
            if intent.increase:
                # a leitura da conta pode atrasar em relação ao fill IOC: vale o maior
                # (mesmo lado) entre o esperado pela execução e o lido
                sign = 1 if intent.is_buy else -1
                after = actual + sign * (result.filled_sz if result.ok else 0.0)
                if account is not None:
                    lido = account.positions.get(coin, 0.0)
                    if lido * after >= 0 and abs(lido) > abs(after):
                        after = lido
            else:
                after = account.positions.get(coin, 0.0)
            if after == 0:
                self._lev_set.pop(coin, None)
            if intent.increase:
                self._persist(self.engine.shrink_to_actual(coin, after, leader))
                return
            flip_close = intent.reduce_only and target != 0 and (target > 0) != (actual > 0)
            if not (flip_close and result.ok and account is not None):
                return
        return

    # ---------- conferência ----------

    def reconcile_account(self) -> AccountState | None:
        account = self._account("conferência")
        if account is None:
            return None
        for coin in sorted(self.engine.coins() | set(account.positions)):
            pos = account.positions.get(coin, 0.0)
            if pos != 0 and not self.engine.legs_for(coin):
                log.warning("Posição órfã em %s (%g) sem perna; fechando", coin, pos)
            self.sync_coin(coin, account, allow_increase=coin in self._entradas)
            self._entradas.discard(coin)
        final = self._account("conferência")
        if final is not None and math.isfinite(final.equity):
            self.store.log_equity(final.equity)
        return final

    def _drain(self) -> None:
        """Processa os eventos já enfileirados (sem esperar)."""
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                return
            if isinstance(ev, FeedRestarted) and self._reconciling:
                continue  # já estamos conferindo
            try:
                self.handle(ev)
            except Exception:  # noqa: BLE001
                log.exception("Erro ao processar evento %r", ev)

    def reconcile(self) -> None:
        if self._reconciling:
            return
        self._reconciling = True
        try:
            self._drain()
            if not self._refresh_mids("conferência"):
                return
            account = self._account("conferência")
            if account is None:
                return
            self._sync_leaders(Source.RECONCILE, account.equity)
            final = self.reconcile_account()
        finally:
            self._reconciling = False
        if final is not None and self._stop_update(final.equity):
            self.trigger_stop()

    # ---------- stop ----------

    def trigger_stop(self) -> None:
        log.error("STOP DIÁRIO disparado (referência %.2f); fechando tudo",
                  self.daily_stop.ref_equity)
        # grava o stop antes de tudo: qualquer falha/Ctrl+C no fechamento ainda impede
        # que o bot volte a operar no mesmo dia UTC. Falha de gravação não impede o
        # fechamento nem a saída.
        self.engine.zerar_pernas("stop")
        try:
            self.store.set_state("stop_dia", self._hoje())
        except Exception:  # noqa: BLE001
            log.exception("Stop: falha ao gravar stop_dia")
        try:
            self._persist()
        except Exception:  # noqa: BLE001
            log.exception("Stop: falha ao gravar as pernas")
        try:
            self._fechar_tudo()
        except KeyboardInterrupt:
            log.error("Stop interrompido (Ctrl+C); posições podem continuar abertas")
        except Exception:  # noqa: BLE001
            log.exception("Erro ao fechar posições no stop; posições podem continuar abertas")
        try:
            self.feed.stop()
        except Exception:  # noqa: BLE001
            log.exception("Falha ao parar o feed")
        log.error("Bot encerrado pelo stop diário")
        raise SystemExit(3)

    def _fechar_tudo(self, rotulo: str = "Stop") -> dict[str, float] | None:
        """Envia ordens reduce-only até zerar a conta. Devolve o que sobrou aberto
        ({} = conta zerada confirmada; None = não foi possível ler a conta)."""
        restante: dict[str, float] | None = None
        for rodada in range(STOP_RODADAS):
            if rodada:
                self.sleep_fn(STOP_PAUSA_S)
            self._refresh_mids(rotulo.lower())
            account = self._account(rotulo.lower())
            if account is None:
                continue
            restante = {c: p for c, p in account.positions.items() if p != 0}
            if not restante:
                break
            for coin, pos in restante.items():
                info = self._coin_info(coin)
                mid = self.market.mid(coin)
                if info is None or mid is None:
                    log.error("%s: sem preço/metadados de %s; não foi possível fechar",
                              rotulo, coin)
                    continue
                sz = round_size(abs(pos), info.sz_decimals)
                if sz <= 0:
                    continue
                intent = OrderIntent(coin, pos < 0, sz, True, False)
                result = self.executor.send(intent, mid, info)
                self.store.log_order(intent, result, mid)
                log.info("%s: fechando %s %g: %s", rotulo, coin, sz, "ok" if result.ok else
                         f"falhou ({result.error})")
        else:
            account = self._account(rotulo.lower())
            if account is not None:
                restante = {c: p for c, p in account.positions.items() if p != 0}
        if restante is None:
            log.error("%s: não foi possível confirmar que a conta está zerada", rotulo)
        elif restante:
            log.error("%s: posições ainda abertas após %d rodadas: %s", rotulo, STOP_RODADAS,
                      restante)
        return restante

    # ---------- comando fechar ----------

    def fechar(self) -> int:
        """Comando `python -m hlbot fechar`: fecha todas as posições da conta (com
        confirmação) e zera o tamanho das pernas, para que o bot não reabra essas
        posições na próxima partida (só copia os próximos aumentos dos líderes)."""
        try:
            if not self._refresh_mids("fechar"):
                return 1
            account = self._account("fechar")
            if account is None:
                return 1
            abertas = {c: p for c, p in account.positions.items() if p != 0}
            if not abertas:
                print(f"Nenhuma posição aberta ({self.settings.mode}).")
            else:
                print(f"Posições abertas ({self.settings.mode}):")
                for coin, pos in sorted(abertas.items()):
                    mid = self.market.mid(coin)
                    valor = f"  ~US$ {abs(pos) * mid:,.2f}" if mid else ""
                    lado = "comprado" if pos > 0 else "vendido"
                    print(f"  {coin}: {lado} {abs(pos):g}{valor}")
                print("Pare o bot antes (Ctrl+C), senão ele pode reabrir as posições.")
                resposta = self.input_fn(
                    f"Digite FECHAR para fechar {len(abertas)} posição(ões) a mercado: ")
                if resposta.strip() != "FECHAR":
                    print("Cancelado; nada foi enviado.")
                    return 1
            self.engine.zerar_pernas("fechar")
            self._persist()
            if not abertas:
                return 0
            restante = self._fechar_tudo("Fechar")
            if restante == {}:
                print("Conta zerada.")
                return 0
            print("Atenção: não foi possível confirmar que tudo fechou; veja o log e o site.")
            return 1
        except KeyboardInterrupt:
            log.error("Fechar interrompido (Ctrl+C); posições podem continuar abertas")
            return 1
        finally:
            self.store.close()

    # ---------- loop ----------

    def _loop(self) -> None:
        periodo = self.settings.execucao.reconcile_s
        proximo = time.monotonic() + periodo
        while True:
            try:
                ev = self.events.get(timeout=max(0.0, proximo - time.monotonic()))
            except queue.Empty:
                ev = None
            if ev is not None:
                try:
                    self.handle(ev)
                except Exception:  # noqa: BLE001
                    log.exception("Erro ao processar evento %r", ev)
            if time.monotonic() >= proximo:
                try:
                    self.reconcile()
                except Exception:  # noqa: BLE001
                    log.exception("Erro na conferência")
                proximo = time.monotonic() + periodo

    def run(self) -> None:
        try:
            self.startup()
            self._loop()
        except KeyboardInterrupt:
            try:
                self.feed.stop()
            except Exception:  # noqa: BLE001
                log.exception("Falha ao parar o feed")
            log.info("Encerrado sem fechar posições")
        finally:
            self.store.close()


def main(argv: list[str] | tuple[str, ...] = ()) -> int:
    argv = list(argv)
    if argv not in ([], ["fechar"], ["lideres"]):
        print("Uso: python -m hlbot [fechar | lideres]")
        return 1
    if argv == ["lideres"]:
        from hlbot.lideres import atualizar
        return atualizar()
    try:
        settings = load_settings()
    except ConfigError as e:
        print(f"Erro de configuração: {e}")
        return 1
    logsetup.setup(settings.log_dir, [settings.secret_key or ""])

    from hyperliquid.info import Info
    from hyperliquid.utils.constants import MAINNET_API_URL

    from hlbot.executor import make_executor
    from hlbot.feed import LeaderFeed
    from hlbot.market import LeaderSource, MarketData

    store = Store(settings.db_path)
    try:
        engine = Engine(settings.risco, settings.lideres, store.load_legs())
        market = MarketData(Info(settings.exec_url or MAINNET_API_URL, skip_ws=True,
                                 timeout=HTTP_TIMEOUT_S))
        leaders_src = LeaderSource(Info(settings.leader_url, skip_ws=True,
                                        timeout=HTTP_TIMEOUT_S))
        executor = make_executor(settings, store, market)
    except Exception:  # noqa: BLE001 - rede/SDK na montagem
        log.exception("Falha ao preparar o bot")
        store.close()
        return 1
    events: queue.Queue = queue.Queue()
    feed = LeaderFeed(settings.lideres, events)
    bot = Bot(settings, store, engine, executor, market, leaders_src, feed, events=events)
    if argv == ["fechar"]:
        return bot.fechar()
    try:
        bot.run()
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    return 0

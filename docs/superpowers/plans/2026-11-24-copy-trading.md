# Bot de copy trading Hyperliquid — Plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bot local que copia, com tamanho proporcional, as posições de perpétuos de 6 a 10 líderes da mainnet da Hyperliquid, em três modos (`simulacao`, `testnet`, `mainnet`).

**Architecture:** Uma única thread principal consome uma fila de eventos. Os eventos vêm do WebSocket `userFills` dos líderes (mainnet) e de um timer de conferência. Um `Engine` puro mantém as "pernas" (líder × moeda) e calcula a posição-alvo por moeda. O `Bot` compara alvo e posição real e manda a diferença a um `Executor` (simulado ou real). O estado fica em SQLite, um arquivo por modo.

**Tech Stack:** Python 3.14 (`.venv`), `hyperliquid-python-sdk` 0.24.0, `python-dotenv`, `tomllib` (stdlib), `sqlite3` (stdlib), `pytest`.

**Spec:** `docs/superpowers/specs/2026-11-24-copy-trading-design.md`

## Global Constraints

- **Credenciais:** nunca ler `.env` diretamente, nem imprimir ou registrar `HL_API_SECRET_KEY`. Carregar só com `python-dotenv` (`load_dotenv()`).
- **Variáveis de ambiente:** `HL_ACCOUNT_ADDRESS`, `HL_API_SECRET_KEY`, `HL_NETWORK`, `MODE`. `MODE` ∈ {`simulacao`, `testnet`, `mainnet`} e vale `simulacao` quando ausente.
- **Fonte dos líderes:** sempre mainnet (`hyperliquid.utils.constants.MAINNET_API_URL`).
- **Rede de execução:** `simulacao` → nenhuma (preços da mainnet); `testnet` → `TESTNET_API_URL` (preços da testnet); `mainnet` → `MAINNET_API_URL`.
- **Só o dex principal de perps:** ignorar moedas com `:` (HIP-3) e moedas spot (`@N` ou com `/`).
- **Ordem mínima:** notional US$10 (`MIN_NOTIONAL = 10.0`). Abaixo disso, não envia, exceto o fechamento total reduce-only quando o alvo é 0.
- **Arredondamento:** tamanho em `szDecimals`; preço com 5 algarismos significativos e no máx. `6 - szDecimals` casas (inteiros sempre válidos).
- **Ordens:** IOC limite em `mid × (1 ± slippage_max_pct/100)`; reduções com `reduce_only=True`.
- **WebSocket:** máx. 10 líderes (`len(lideres) <= 10`, validado). A conta do bot é sempre consultada por REST.
- **Conferência:** a cada `reconcile_s` segundos (padrão 10).
- **Stop diário:** em UTC. Ao disparar: fecha tudo, marca todas as pernas como `ignorada_ate_zerar` (motivo `stop`), grava `stop_dia` e encerra. Partida no mesmo dia UTC é recusada.
- **Mainnet:** exige digitar `CONFIRMO` na partida.
- **Ctrl+C:** encerra limpo sem fechar posições.
- **Arquivos:** banco `data/hlbot-<modo>.db`; log `logs/hlbot.log` (rotativo, 5 MB × 5).
- **Interface:** mensagens de log e de terminal em português.
- **Regra "nunca completar":** depois de corte por teto, de execução parcial ou de rejeição de um **aumento**, a proporção da perna é reduzida ao que de fato existe. Só reduções e zeragens são retentadas pela conferência.

## Review Focus

1. **Moeda do líder que não existe na rede de execução** (testnet sem a moeda, spot, HIP-3) → a perna fica `ignorada_ate_zerar` com motivo `moeda_indisponivel`, sem exceção. Teste em Task 4 (`test_moeda_indisponivel`) e em Task 7 (`test_parse_ignora_spot_e_hip3`).
2. **Líder com patrimônio 0, endereço inválido ou consulta falhando** → nada é copiado daquele líder naquele ciclo, sem divisão por zero, e o bot segue com os demais. Teste em Task 4 (`test_patrimonio_lider_zero`) e Task 8 (`test_falha_consulta_lider_nao_derruba`).
3. **Ordem de aumento rejeitada ou parcial** (margem insuficiente) → registrada; a proporção é ajustada ao que executou e a conferência não persegue. Teste em Task 8 (`test_aumento_rejeitado_nao_persegue`).
4. **Partida com posição na conta e sem pernas salvas** (banco apagado) → por ser conta exclusiva, a conferência fecha a posição e registra um aviso explícito. Teste em Task 8 (`test_posicao_orfa_e_fechada`).
5. **WebSocket morre em silêncio, ou Ctrl+C no meio** → a conferência continua corrigindo, a reconexão recria a assinatura, e Ctrl+C sai sem ordens de fechamento e com o banco consistente. Teste em Task 7 (`test_reconecta_quando_thread_morre`) e Task 8 (`test_ctrl_c_nao_fecha`).

---

## Estrutura de arquivos

```
hlbot/
  __init__.py
  __main__.py     # python -m hlbot → app.main()
  config.py       # Settings: .env + config.toml, validação
  models.py       # dataclasses e enums compartilhados
  rounding.py     # round_size, round_price
  risk.py         # tetos e DailyStop (puro)
  engine.py       # pernas, alvos, plan_order (puro)
  store.py        # SQLite
  market.py       # MarketData (meta/mids da rede de execução) e LeaderSource (mainnet)
  executor.py     # SimExecutor, LiveExecutor
  feed.py         # parse_fills_message, LeaderFeed (WS + reconexão)
  logsetup.py     # logging + filtro de segredos
  app.py          # Bot: partida, loop de eventos, sync, conferência, stop
tests/
  conftest.py  test_config.py  test_rounding.py  test_risk.py  test_engine.py
  test_store.py  test_executor.py  test_feed.py  test_app.py
config.example.toml  requirements.txt  requirements-dev.txt  .gitignore  README.md
```

Comandos (PowerShell, na pasta `hlbot`): testes com `.\.venv\Scripts\python.exe -m pytest -q`.

---

### Task 1: Estrutura do projeto e configuração

**Files:**
- Create: `.gitignore`, `requirements.txt`, `requirements-dev.txt`, `config.example.toml`, `hlbot/__init__.py`, `hlbot/config.py`, `tests/conftest.py`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - `Mode = Literal["simulacao","testnet","mainnet"]`
  - `@dataclass(frozen=True) Leader(nome: str, endereco: str, fatia_pct: float)`
  - `@dataclass(frozen=True) RiskConfig(teto_alavancagem_moeda: float, teto_alavancagem_conta: float, stop_diario_pct: float, moedas_permitidas: frozenset[str], moedas_bloqueadas: frozenset[str])` com o método `moeda_permitida(coin) -> bool`
  - `@dataclass(frozen=True) ExecConfig(slippage_max_pct: float, reconcile_s: float, sim_slippage_pct: float, sim_taxa_pct: float)`
  - `@dataclass(frozen=True) Settings(mode: Mode, account_address: str | None, secret_key: str | None = field(repr=False), lideres: tuple[Leader, ...], risco: RiskConfig, execucao: ExecConfig, capital_simulacao_usd: float, db_path: Path, log_dir: Path)` com as propriedades `exec_url: str | None` e `leader_url: str`
  - `load_settings(config_path: Path = Path("config.toml"), env: Mapping[str,str] | None = None) -> Settings`. Com `env=None`, chama `load_dotenv()` e usa `os.environ`. Erros levantam `ConfigError(Exception)` com mensagem em português.

- [ ] **Step 1: Inicializar o git e as dependências**

`git init`. Criar o `.gitignore` com `.env`, `.venv/`, `data/`, `logs/`, `__pycache__/`, `*.pyc`, `config.toml`, `.pytest_cache/`. `requirements.txt` com `hyperliquid-python-sdk==0.24.0` e `python-dotenv`. `requirements-dev.txt` com `-r requirements.txt` e `pytest`. Rodar `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`.

`config.example.toml` é o exemplo da seção 6.6 do spec, mais `sim_slippage_pct = 0.05` e `sim_taxa_pct = 0.045` em `[execucao]`.

Verificar: `git status` **não** lista `.env`.

- [ ] **Step 2: Escrever os testes que falham** em `tests/test_config.py` (usar `tmp_path` e `env` explícito, nunca o `.env` real):

```python
def test_padrao_simulacao_sem_chaves(tmp_path): # MODE ausente → "simulacao"; account/secret podem faltar
def test_fatias_somando_mais_de_100_falha(tmp_path): # 60 + 50 → ConfigError
def test_mais_de_10_lideres_falha(tmp_path)
def test_endereco_invalido_falha(tmp_path): # tem que casar com ^0x[0-9a-fA-F]{40}$
def test_mode_invalido_falha(tmp_path): # MODE="real" → ConfigError
def test_hl_network_divergente_falha(tmp_path): # MODE=testnet, HL_NETWORK=mainnet → ConfigError
def test_testnet_exige_chaves(tmp_path): # MODE=testnet sem HL_API_SECRET_KEY → ConfigError
def test_urls_por_modo(tmp_path): # simulacao: exec_url None; testnet: TESTNET_API_URL; leader_url sempre MAINNET_API_URL
def test_segredo_nao_aparece_no_repr(tmp_path): # "deadbeef" not in repr(settings)
def test_db_por_modo(tmp_path): # db_path.name == "hlbot-testnet.db"
```

- [ ] **Step 3: Rodar e ver falhar**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_config.py -q` → FAIL (ImportError).

- [ ] **Step 4: Implementar `hlbot/config.py`**

Ler o TOML com `tomllib`. Comparar `HL_NETWORK` sem diferenciar maiúsculas e só em `testnet`/`mainnet`. `db_path = Path("data")/f"hlbot-{mode}.db"`.

- [ ] **Step 5: Rodar e ver passar** → PASS.

- [ ] **Step 6: Commit** — `git add -A && git commit -m "feat: estrutura e configuracao"` (conferir antes que `.env` não está staged).

---

### Task 2: Modelos e arredondamento

**Files:**
- Create: `hlbot/models.py`, `hlbot/rounding.py`, `tests/test_rounding.py`

**Interfaces:**
- Produces (`models.py`):
  - `class LegState(str, Enum): SEGUINDO="seguindo"; IGNORADA="ignorada_ate_zerar"`
  - `class Source(str, Enum): WS="ws"; RECONCILE="reconcile"; STARTUP="startup"`
  - `@dataclass Leg(leader: str, coin: str, state: LegState, side: int, ratio: float, leader_pos: float, reason: str | None = None)`. `side` é +1/−1. `ratio` é a quantidade da conta por unidade do líder (≥ 0). O alvo da perna é `leader_pos * ratio` (com sinal).
  - `@dataclass(frozen=True) CoinInfo(coin: str, sz_decimals: int, max_leverage: int, only_isolated: bool)`
  - `@dataclass(frozen=True) Decision(leader: str, coin: str, action: str, reason: str, detail: str = "")`. `action` ∈ {"seguir","ajustar","ignorar","zerar","remover"}.
  - `@dataclass(frozen=True) OrderIntent(coin: str, is_buy: bool, sz: float, reduce_only: bool, increase: bool)`
  - `@dataclass(frozen=True) OrderResult(ok: bool, filled_sz: float, avg_px: float | None, error: str | None, raw: object = None)`. `filled_sz` ≥ 0.
  - `@dataclass AccountState(equity: float, positions: dict[str, float])`, com tamanho com sinal.
  - `@dataclass(frozen=True) LeaderState(equity: float, positions: dict[str, float], leverage: dict[str, tuple[int, bool]])`. `leverage[coin] = (valor, is_cross)` das posições abertas.
- Produces (`rounding.py`): `round_size(sz: float, sz_decimals: int) -> float` (trunca em direção a zero); `round_price(px: float, sz_decimals: int) -> float`.

- [ ] **Step 1: Testes que falham** (`tests/test_rounding.py`):

```python
assert round_size(1.23456, 3) == 1.234
assert round_size(-0.0009, 3) == 0.0
assert round_price(1234.56, 0) == 1234.6     # 5 sig figs
assert round_price(0.00123456, 0) == 0.001235 # 5 sig → 0.0012346, depois ≤ 6 decimais
assert round_price(0.00123456, 2) == 0.0012   # ≤ 4 decimais
assert round_price(123456.7, 0) == 123457.0  # inteiro sempre válido
```

- [ ] **Step 2: Rodar** → FAIL.
- [ ] **Step 3: Implementar.** `round_price`: `round(float(f"{px:.5g}"), 6 - sz_decimals)`, mesma regra do `Exchange._slippage_price` do SDK. Para `px >= 1e5`, arredondar para inteiro.
- [ ] **Step 4: Rodar** → PASS.
- [ ] **Step 5: Commit** `feat: modelos e arredondamento`.

---

### Task 3: Risco (tetos e stop diário)

**Files:**
- Create: `hlbot/risk.py`, `tests/test_risk.py`

**Interfaces:**
- Consumes: `RiskConfig` (Task 1).
- Produces:
  - `coin_cap_notional(cfg: RiskConfig, fatia_pct: float, account_equity: float) -> float` = `teto_alavancagem_moeda * fatia_pct/100 * account_equity`
  - `account_room_notional(cfg: RiskConfig, account_equity: float, total_notional_now: float) -> float` = `max(0, teto_alavancagem_conta*account_equity - total_notional_now)`
  - `class DailyStop(pct: float)` com os métodos `start(equity: float, now: datetime) -> None`, `update(equity: float, now: datetime) -> bool` (True = disparou) e as propriedades `day: date` e `ref_equity: float`. Na virada do dia UTC, a referência passa a ser o patrimônio da primeira atualização do novo dia.

- [ ] **Step 1: Testes que falham:**

```python
def test_coin_cap(): # teto 5, fatia 30, eq 1000 → 1500.0
def test_room_nunca_negativo(): # teto 3, eq 1000, total 3500 → 0.0
def test_stop_dispara_em_5pct(): # start 1000 → update 951 False → update 950 True
def test_stop_reinicia_no_dia_seguinte(): # start 1000 em 2026-11-24T23:00Z; update 960 em 2026-11-25T00:01Z → False e ref_equity == 960
```

- [ ] **Step 2: Rodar** → FAIL. **Step 3: Implementar.** **Step 4: Rodar** → PASS. **Step 5: Commit** `feat: travas de risco`.

---

### Task 4: Engine (pernas, alvos, plano de ordem)

**Files:**
- Create: `hlbot/engine.py`, `tests/test_engine.py`

**Interfaces:**
- Consumes: `models.*`, `risk.coin_cap_notional`, `risk.account_room_notional`, `RiskConfig`, `Leader`.
- Produces:
  - `@dataclass Ctx(account_equity: float, leader_equity: float, px: float, coin_info: CoinInfo | None, total_notional_now: float)`. `coin_info=None` significa moeda indisponível na rede de execução. `total_notional_now` = Σ|tamanho_alvo × px| em todas as moedas **antes** desta mudança.
  - `class Engine(risk: RiskConfig, leaders: Sequence[Leader], legs: dict[tuple[str,str], Leg] | None = None)`
    - `on_leader_change(leader: str, coin: str, new_pos: float, source: Source, ctx: Ctx) -> list[Decision]`
    - `target(coin: str) -> float`: Σ `leader_pos*ratio` das pernas `SEGUINDO` na moeda.
    - `coins() -> set[str]`: moedas com alguma perna `SEGUINDO`.
    - `legs_for(coin: str) -> list[Leg]` e `all_legs() -> list[Leg]`
    - `shrink_to_actual(coin: str, actual: float) -> list[Decision]`: se `abs(actual) < abs(target(coin))` e o lado é o mesmo (ou `actual==0`), multiplica `ratio` de todas as pernas `SEGUINDO` da moeda por `abs(actual)/abs(target)`. Se o fator for 0, elas viram `IGNORADA` com motivo `nao_executado`.
    - `mark_all_ignored(reason: str) -> None`
    - `dirty_legs() -> list[Leg]` e `removed_legs() -> list[tuple[str,str]]`, esvaziados a cada chamada, para o `Store` persistir.
  - `plan_order(coin: str, target: float, actual: float, px: float, sz_decimals: int) -> OrderIntent | None` (função do módulo)

**Regras de `on_leader_change`** (`old` = `leg.leader_pos`, ou 0 sem perna):

| Situação | Resultado |
|---|---|
| sem perna, `new_pos == 0` | nada |
| sem perna, `new_pos != 0`, `source != WS` | `IGNORADA` (`perdida` ou `pre_existente` se STARTUP) |
| sem perna, WS, `coin_info is None` | `IGNORADA` `moeda_indisponivel` |
| sem perna, WS, `not risk.moeda_permitida(coin)` | `IGNORADA` `moeda_bloqueada` |
| sem perna, WS, `leader_equity <= 0` ou `account_equity <= 0` | `IGNORADA` `patrimonio_invalido` |
| sem perna, WS, `target(coin)` com lado oposto a `new_pos` | `IGNORADA` `conflito` |
| sem perna, WS, ok | `ratio = fatia/100*acc_eq/leader_eq`; tamanho = `min(abs(new_pos)*ratio, coin_cap/px, room/px)`; se `tamanho*px < MIN_NOTIONAL` → `IGNORADA` `abaixo_minimo`; senão `SEGUINDO` com `ratio = tamanho/abs(new_pos)` |
| perna `IGNORADA`, `new_pos == 0` ou lado mudou | remove a perna (lado mudou + WS → reavalia como abertura) |
| perna `IGNORADA`, mesmo lado | só atualiza `leader_pos` |
| `SEGUINDO`, `new_pos == 0` | remove (alvo da perna = 0) |
| `SEGUINDO`, lado mudou, WS | remove e reavalia `new_pos` como abertura |
| `SEGUINDO`, lado mudou, não-WS | `IGNORADA` `virada_perdida` (alvo 0) |
| `SEGUINDO`, `abs(new) < abs(old)` | `leader_pos = new` (redução proporcional) |
| `SEGUINDO`, aumento, não-WS | `ratio = abs(old)*ratio/abs(new)` (não persegue) |
| `SEGUINDO`, aumento, WS | acréscimo desejado limitado por `coin_cap/px - abs(old)*ratio` e `room/px`; `ratio = (abs(old)*ratio + acréscimo_permitido)/abs(new)` |

Toda mudança devolve um `Decision` com `reason` (os mesmos nomes de motivo da tabela).

**`plan_order`:** `delta = round_size(target - actual, sz_decimals)`. Se `delta == 0` → None. `increase = abs(target) > abs(actual) and (actual == 0 or sign(target)==sign(actual))`. Se `target == 0` → fecha `abs(actual)` com reduce-only, qualquer que seja o tamanho. Caso contrário, se `abs(delta)*px < MIN_NOTIONAL` → None. Quando `target` e `actual` têm lados opostos: primeiro fecha (reduce_only, `sz=abs(actual)`), e o resto fica para a próxima sincronização.

- [ ] **Step 1: Testes que falham** (`tests/test_engine.py`). Usar dois líderes, `A` fatia 50 e `B` fatia 30, risco com teto moeda 5, conta 3, `acc_eq=1000`, `leader_eq=10000`, `px=100`, `CoinInfo("BTC",3,40,False)`, `total_notional_now=0`:

```python
def test_abertura_proporcional():      # A abre +10 via WS → ratio 0.05; target("BTC") == 0.5
def test_pre_existente_ignorada():     # STARTUP +10 → IGNORADA "pre_existente"; target 0
def test_abertura_perdida_ignorada():  # RECONCILE +10 sem perna → IGNORADA "perdida"
def test_ignorada_volta_apos_zerar():  # pre_existente; depois 0 (perna removida); depois WS +5 → SEGUINDO
def test_conflito():                   # A +10 seguindo; B -10 WS → B IGNORADA "conflito"; target 0.5
def test_conflito_nao_entra_quando_a_fecha(): # ... A → 0; target 0 (B continua ignorada)
def test_mesmo_lado_soma():            # A +10, B +10 → target 0.5 + 0.3 = 0.8
def test_reducao_proporcional():       # A +10 → +4 → target 0.2
def test_zeragem_exata():              # A +10 → 0 → target == 0.0 e legs_for("BTC") == []
def test_virada_ws():                  # A +10 → -10 via WS → target -0.5
def test_virada_perdida():             # A +10 → -10 via RECONCILE → IGNORADA "virada_perdida"; target 0
def test_teto_moeda_corta_e_grava_ratio(): # leader_eq 1000, A +100 → desejado 50 unid ($5000) > cap $2500 → 25 unid; ratio 0.25
def test_teto_conta_corta():           # total_notional_now=2900 → room 100 → 1 unid
def test_abaixo_minimo():              # A +0.1 → 0.005 unid ($0.5) → IGNORADA "abaixo_minimo"
def test_nunca_completa():             # teto cortou na abertura; depois mais espaço; A aumenta via WS → só o novo acréscimo cabível, não a diferença antiga
def test_aumento_perdido_nao_persegue(): # A +10 → +20 via RECONCILE → target continua 0.5
def test_moeda_indisponivel():         # coin_info None → IGNORADA "moeda_indisponivel"
def test_moeda_bloqueada()
def test_patrimonio_lider_zero():      # leader_equity 0 → IGNORADA "patrimonio_invalido", sem ZeroDivisionError
def test_shrink_to_actual():           # target 0.5, actual 0.2 → target 0.2; actual 0 → pernas IGNORADA "nao_executado"
def test_mark_all_ignored():           # todas IGNORADA "stop"; target 0
def test_plan_order_casos():           # (0.5, 0, 100, 3) → buy 0.5 increase; (0, 0.3) → sell 0.3 reduce_only; (0.55, 0.5) → None (<$10); (0, 0.001) → sell 0.001 reduce_only; (-0.5, 0.3) → sell 0.3 reduce_only
```

- [ ] **Step 2: Rodar** → FAIL.
- [ ] **Step 3: Implementar `hlbot/engine.py`** seguindo a tabela. `MIN_NOTIONAL = 10.0` fica aqui.
- [ ] **Step 4: Rodar** → PASS.
- [ ] **Step 5: Commit** `feat: engine de pernas e alvos`.

---

### Task 5: Persistência SQLite

**Files:**
- Create: `hlbot/store.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: `Leg`, `Decision`, `OrderIntent`, `OrderResult`.
- Produces: `class Store(path: Path)`, que cria o diretório e as tabelas e usa `check_same_thread=False`, com os métodos:
  - `load_legs() -> dict[tuple[str,str], Leg]`, `save_leg(leg)`, `delete_leg(leader, coin)`
  - `log_leader_event(leader, coin, old, new, source: str)`, `log_decision(d: Decision)`, `log_order(intent, result, px: float)`, `log_equity(equity: float)`
  - `get_state(key) -> str | None`, `set_state(key, value: str)`
  - `close()`
  - Tabelas: `pernas`, `eventos_lider`, `decisoes`, `ordens`, `patrimonio`, `estado`, `sim_posicoes(coin PK, size, entry_px)`. Todas as linhas levam `ts` (ISO UTC).
  - `load_sim() -> tuple[float | None, dict[str, tuple[float,float]]]` (caixa e posições) e `save_sim(cash, positions)`

- [ ] **Step 1: Testes que falham:** ida e volta de `Leg` (todos os campos, inclusive `state` e `reason`); `delete_leg`; `set_state("stop_dia","2026-11-24")` sobrevive a reabrir; `log_order` grava uma linha; `save_sim`/`load_sim` ida e volta; banco novo → `load_sim() == (None, {})`.
- [ ] **Step 2: Rodar** → FAIL. **Step 3: Implementar.** Commit a cada escrita. **Step 4** → PASS. **Step 5: Commit** `feat: persistencia sqlite`.

---

### Task 6: Dados de mercado e executores

**Files:**
- Create: `hlbot/market.py`, `hlbot/executor.py`, `tests/test_executor.py`

**Interfaces:**
- Consumes: `models.*`, `rounding.*`, `Store`, `Settings`.
- Produces (`market.py`):
  - `class MarketData(info)`: recebe um `hyperliquid.info.Info` da rede de preços (mainnet em simulacao/mainnet; testnet em testnet), criado com `skip_ws=True`. Métodos: `coin_info(coin) -> CoinInfo | None` (do `info.meta()["universe"]`, cache recarregado a cada 10 min; `isDelisted` → None), `mid(coin) -> float | None` (`all_mids()`, cache por chamada de `refresh_mids()`), `refresh_mids() -> None`.
  - `class LeaderSource(info)`: `Info` mainnet, `skip_ws=True`. Método `state(address) -> LeaderState`, a partir de `info.user_state(address)`: `equity=float(marginSummary.accountValue)`, posições `szi` como float, leverage `(value, type=="cross")`. Método `leverage(address, coin) -> tuple[int, bool] | None` via `info.post("/info", {"type":"activeAssetData","user":address,"coin":coin})`.
- Produces (`executor.py`), com o protocolo `Executor`:
  - `account() -> AccountState`
  - `set_leverage(coin: str, leverage: int, is_cross: bool) -> bool`
  - `send(intent: OrderIntent, mid: float, coin_info: CoinInfo) -> OrderResult`
  - `class SimExecutor(store: Store, capital: float, market: MarketData, slippage_pct: float, taxa_pct: float)`. O caixa começa em `capital` se `load_sim()` vier vazio. Executa sempre no tamanho total, a `mid*(1±slippage)`, cobrando a taxa sobre o notional. O PnL realizado vai para o caixa. `equity = caixa + Σ(size*(mid-entry))`. `set_leverage` só registra e devolve True.
  - `class LiveExecutor(exchange, info, account_address: str)`. Construir com `make_live_executor(settings) -> LiveExecutor`, que levanta `RuntimeError` se `settings.mode == "simulacao"` e usa `eth_account.Account.from_key(settings.secret_key)` e `Exchange(wallet, settings.exec_url, account_address=settings.account_address)`. `send` monta o preço com `round_price(mid*(1±slippage_max_pct/100), sz_decimals)` e chama `exchange.order(coin, is_buy, sz, px, {"limit":{"tif":"Ioc"}}, reduce_only)`. Interpreta `resp["response"]["data"]["statuses"][0]`: com `"filled"` → ok com `totalSz`/`avgPx`; com `"error"` → `ok=False` e a mensagem; `resp["status"] != "ok"` → `ok=False`. Exceções de rede viram `OrderResult(False, 0, None, str(e))`. `account()` usa `info.user_state(account_address)`.
  - `make_executor(settings, store, market) -> Executor`

- [ ] **Step 1: Testes que falham** (fakes em vez de rede):

```python
def test_sim_compra_e_vende_com_pnl():  # capital 1000, mid 100, slippage 0, taxa 0: compra 1 → pos 1; mid 110 → equity 1010; vende 1 → caixa 1010, pos vazia
def test_sim_taxa():                    # taxa 0.045% em notional 100 → caixa -0.045
def test_sim_persiste():                # novo SimExecutor com o mesmo Store retoma caixa e posições
def test_live_recusa_simulacao():       # make_live_executor(settings mode simulacao) → RuntimeError
def test_live_interpreta_filled():      # FakeExchange devolve {"status":"ok","response":{"data":{"statuses":[{"filled":{"totalSz":"0.5","avgPx":"100.1","oid":1}}]}}} → OrderResult(ok=True, filled_sz=0.5, avg_px=100.1)
def test_live_interpreta_erro():        # statuses [{"error":"Insufficient margin..."}] → ok False, filled 0
def test_live_excecao_rede():           # FakeExchange.order levanta ConnectionError → ok False
def test_live_preco_ioc():              # compra, mid 100, slippage 1% → limit_px 101.0, order_type {"limit":{"tif":"Ioc"}}
def test_market_ignora_delistada():     # universe com isDelisted True → coin_info None
```

- [ ] **Step 2: Rodar** → FAIL. **Step 3: Implementar.** **Step 4** → PASS. **Step 5: Commit** `feat: mercado e executores`.

---

### Task 7: Feed de líderes por WebSocket

**Files:**
- Create: `hlbot/feed.py`, `tests/test_feed.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) LeaderPosEvent(leader: str, coin: str, new_pos: float, source: Source)`
  - `@dataclass(frozen=True) FeedRestarted()`
  - `parse_fills_message(msg: dict, address_to_name: dict[str,str]) -> list[LeaderPosEvent]`. Ignora `isSnapshot` verdadeiro, moedas com `:`, que começam com `@` ou contêm `/`. Para cada moeda, usa o fill de maior `tid` e calcula `new_pos = float(startPosition) + float(sz)` se `side=="B"`, senão `- float(sz)`. `source=WS`. O endereço é comparado em minúsculas.
  - `class LeaderFeed(leaders: Sequence[Leader], out: queue.Queue, info_factory: Callable[[], Info] | None = None, check_s: float = 5.0)`:
    - `start()`: cria o `Info` (padrão: `Info(MAINNET_API_URL, skip_ws=False)`) e assina `{"type":"userFills","user":endereco}` por líder. O callback põe eventos em `out`.
    - Uma thread vigia a cada `check_s`. Se `info.ws_manager` não estiver vivo, chama `disconnect_websocket()` (ignorando erros), recria o `Info`, assina de novo e põe `FeedRestarted()` em `out`. Backoff 1, 2, 4… até 60 s.
    - `stop()`

- [ ] **Step 1: Testes que falham:**

```python
def test_parse_snapshot_ignorado()
def test_parse_compra_venda():         # startPosition "1.0", sz "0.5", side "A" → new_pos 0.5
def test_parse_ultimo_fill_por_moeda(): # dois fills de BTC (tid 1 e 2) → 1 evento com a posição do tid 2
def test_parse_ignora_spot_e_hip3():   # coins "@107", "PURR/USDC", "xyz:TSLA" → []
def test_parse_endereco_maiusculo()
def test_reconecta_quando_thread_morre(): # info_factory devolve fakes; o primeiro ws_manager.is_alive() → False; depois de check → factory chamado 2×, assinaturas refeitas, FeedRestarted na fila
```

- [ ] **Step 2: Rodar** → FAIL. **Step 3: Implementar.** **Step 4** → PASS. **Step 5: Commit** `feat: feed websocket dos lideres`.

---

### Task 8: Bot (partida, loop, sincronização, conferência, stop)

**Files:**
- Create: `hlbot/logsetup.py`, `hlbot/app.py`, `hlbot/__main__.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: tudo acima.
- Produces:
  - `logsetup.setup(log_dir: Path, secrets: Sequence[str]) -> None`: terminal INFO e arquivo rotativo DEBUG (`maxBytes=5_000_000, backupCount=5`), com um `logging.Filter` que troca qualquer segredo não vazio por `***`. Também baixa o nível do logger `hyperliquid` e de `websocket` para WARNING, porque o SDK registra o payload assinado em DEBUG.
  - `class Bot(settings, store, engine, executor, market, leaders_src, feed, clock=lambda: datetime.now(UTC), input_fn=input)`:
    - `startup() -> None`:
      1. Se `store.get_state("stop_dia") == hoje UTC` → `SystemExit(2)` com a mensagem "Stop diário já disparou hoje; tente amanhã (UTC)".
      2. Em mainnet, mostra o resumo e lê `input_fn`. Se não for exatamente `CONFIRMO` → `SystemExit(1)`.
      3. Para cada líder (falha na consulta → log e pula o líder): `on_leader_change(..., Source.STARTUP)` em todas as moedas com posição. Pernas salvas cujo líder não tem a moeda recebem `new_pos=0`.
      4. `reconcile_account()`, `DailyStop.start(equity)`, `feed.start()`.
    - `handle(event) -> None`:
      - `LeaderPosEvent` → monta o `Ctx` (equity do líder em cache da última conferência; se faltar, consulta), chama `engine.on_leader_change`, persiste, faz `sync_coin(coin)` e depois `DailyStop.update(executor.account().equity)`. Se disparar, chama `trigger_stop()`.
      - `FeedRestarted` → `reconcile()`.
    - `sync_coin(coin) -> None`:
      - `plan_order(engine.target(coin), conta.positions.get(coin,0), mid, szDecimals)`.
      - Num aumento sem alavancagem definida na moeda: lê `leaders_src.leverage(endereço do líder da primeira perna SEGUINDO, coin)`, chama `executor.set_leverage(min(lev, int(teto_moeda), max_leverage), is_cross and not only_isolated)` e guarda em `self._lev_set`. A chave é removida quando a moeda zera.
      - Depois de enviar: `log_order`. Se `intent.increase`, chama `engine.shrink_to_actual(coin, posição_real_depois)` (regra "nunca completar").
      - Uma redução que falhou fica para a próxima conferência.
    - `reconcile() -> None`:
      - Para cada líder: `leaders_src.state`, atualiza o cache de equity e chama `on_leader_change(..., Source.RECONCILE)` nas moedas com posição e nas pernas sem posição (→ 0).
      - Depois `reconcile_account()`: `sync_coin` para `engine.coins() ∪ conta.positions` e `log_equity`.
      - Moeda da conta sem perna → registra WARNING "posição órfã ... fechando" e fecha.
      - No fim, `DailyStop.update` → se disparou, `trigger_stop()`.
    - `trigger_stop() -> None`:
      - Faz até 5 rodadas de reduce-only fechando todas as posições até a conta ficar zerada, e registra ERROR se sobrar algo.
      - `engine.mark_all_ignored("stop")`, persiste as pernas, `set_state("stop_dia", hoje)`, `feed.stop()`, `SystemExit(3)`.
    - `run() -> None`: `startup()`. Em loop: `queue.get(timeout=…)` até o próximo tick de `reconcile_s`; quando o tick vence, `market.refresh_mids()` e `reconcile()`. Exceções em `handle`/`reconcile` → log com traceback e segue. `KeyboardInterrupt` → `feed.stop()`, `store.close()`, mensagem "Encerrado sem fechar posições".
  - `app.main() -> int`: `load_settings()` (`ConfigError` → imprime e retorna 1), `logsetup.setup`, monta tudo e chama `Bot.run()`.
  - `__main__.py`: `raise SystemExit(main())`.

- [ ] **Step 1: Testes que falham** (`tests/test_app.py`, com fakes de `LeaderSource`, `MarketData` e `LeaderFeed`, `SimExecutor` real com `Store(tmp_path)` e clock fixo):

```python
def test_fluxo_abre_e_fecha():          # líder A eq 10000; evento WS BTC +10, mid 100 → conta simulada BTC 0.05 (fatia 50, capital 1000); evento 0 → conta vazia
def test_startup_pre_existente_nao_copia(): # líder já com BTC → conta continua vazia; perna IGNORADA salva
def test_stop_diario_fecha_e_marca():   # mid cai até equity -5% → SystemExit(3); conta vazia; stop_dia gravado; pernas IGNORADA "stop"
def test_recusa_partida_apos_stop():    # stop_dia == hoje → SystemExit(2)
def test_mainnet_exige_confirmo():      # input_fn devolve "sim" → SystemExit(1); nenhum executor.send
def test_aumento_rejeitado_nao_persegue(): # executor fake devolve ok False no aumento → target vira 0 (pernas "nao_executado"); reconcile seguinte não envia ordem
def test_posicao_orfa_e_fechada():      # conta com ETH 1.0 sem perna → reconcile envia reduce-only sell 1.0 e loga WARNING
def test_falha_consulta_lider_nao_derruba(): # LeaderSource.state levanta para B → A continua sendo processado
def test_ctrl_c_nao_fecha():            # queue.get levanta KeyboardInterrupt → nenhum send reduce_only; store fechado
def test_alavancagem_definida_uma_vez(): # dois aumentos em BTC → set_leverage chamado 1× com min(20, 5, 40)=5, is_cross do líder
def test_log_nao_vaza_segredo(tmp_path, caplog): # logger.info("chave deadbeef") → arquivo de log contém "***" e não "deadbeef"
```

- [ ] **Step 2: Rodar** → FAIL. **Step 3: Implementar.** **Step 4** → PASS (suíte inteira: `.\.venv\Scripts\python.exe -m pytest -q`). **Step 5: Commit** `feat: bot e loop principal`.

---

### Task 9: Teste ao vivo em simulação e README

**Files:**
- Create: `README.md` (português), `config.toml` local (ignorado pelo git)

- [ ] **Step 1: README** com: o que o bot faz; os três modos e como subir de nível; como criar o `config.toml` a partir do exemplo; o comando `.\.venv\Scripts\python.exe -m hlbot`; o aviso do faucet da testnet (exige depósito na mainnet do mesmo endereço); onde ficam o log e o banco; o que Ctrl+C faz.
- [ ] **Step 2: Rodar em simulação com dados reais.** Pedir ao usuário 1 ou 2 endereços de líderes ativos para o `config.toml` (não inventar endereços), com `MODE` ausente ou `simulacao`. Rodar por ~3 minutos.
  Esperado: o log mostra a partida, as pernas `pre_existente` dos líderes, conferências a cada 10 s sem erro e nenhuma chamada a `Exchange`. Encerrar com Ctrl+C → "Encerrado sem fechar posições".
- [ ] **Step 3: Conferir o banco** `data/hlbot-simulacao.db` (tabelas `pernas` e `patrimonio` preenchidas) e o log sem segredos (`Select-String -Path logs\hlbot.log -Pattern "0x[0-9a-fA-F]{64}"` → nenhuma linha).
- [ ] **Step 4: Commit** `docs: readme e validacao em simulacao`.

> O modo testnet (pendências do spec §8: reduce-only < US$10, `update_leverage` com posição aberta, campos de `userFills`) fica para o usuário habilitar depois que a simulação estiver ok. Não faz parte deste plano rodar ordens reais.

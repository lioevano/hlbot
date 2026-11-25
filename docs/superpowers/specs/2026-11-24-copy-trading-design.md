# Bot de copy trading de perpétuos na Hyperliquid — Design

> **Atualização 2026-11-25:** as regras de "ignorada até zerar" foram substituídas por "seguindo com tamanho 0" — ver `2026-11-25-delta-sem-zerar-design.md`.

Data: 2026-11-24 · Status: rascunho para aprovação

## 1. Intenção

Um bot que roda só neste computador (Windows, PowerShell, `.venv` com
`hyperliquid-python-sdk` 0.24.0) e copia automaticamente as operações de
perpétuos de **6 a 10 traders líderes** da mainnet da Hyperliquid para a conta
do usuário, com tamanho **proporcional ao capital** e travas de risco. O
usuário sobe de nível só quando o anterior funcionar:
`simulacao` → `testnet` → `mainnet`.

Referências: docs oficiais (https://hyperliquid.gitbook.io/hyperliquid-docs/llms.txt)
e SDK (https://github.com/hyperliquid-dex/hyperliquid-python-sdk).

## 2. Objetivos, não-objetivos, anti-objetivos

**Objetivos**
- Seguir vários líderes ao mesmo tempo, cada um com uma fatia configurável do capital.
- Reagir em menos de ~1 s aos fills dos líderes e corrigir desvios sozinho.
- Os três modos com o mesmo código de decisão; só a execução muda.
- Travas: teto de alavancagem (por moeda e na conta), lista de moedas, stop de perda diário.
- Registro completo: terminal, arquivo de log e histórico em SQLite.

**Não-objetivos**
- Spot, HIP-3 (dexes de builders) e vaults. Só o dex principal de perpétuos.
- Interface gráfica, servidor ou nuvem. Notificações (Telegram etc.).
- Escolher ou avaliar líderes. O usuário fornece os endereços.
- Copiar ordens limite, TP/SL ou TWAP pendentes do líder. Só posições efetivamente executadas (fills).

**Anti-objetivos** (falha mesmo que "funcione")
- Enviar uma ordem real quando o modo é `simulacao`, ou na mainnet quando o modo é `testnet`.
- Ler, imprimir ou registrar o conteúdo do `.env` ou a chave privada.
- Sobrar resto de posição na sua conta depois que o líder zerou.
- Abrir posição contrária a um líder já copiado (os líderes não devem se "cancelar").
- Continuar operando depois que o stop diário disparou.

## 3. Restrições

- **Credenciais:** `.env` com `HL_ACCOUNT_ADDRESS`, `HL_API_SECRET_KEY`, `HL_NETWORK`, `MODE`.
  Carregar só com `python-dotenv`. Nunca ler o arquivo de outra forma nem imprimir valores.
  `HL_API_SECRET_KEY` é a chave de uma API wallet (agente) que assina em nome de
  `HL_ACCOUNT_ADDRESS`. Consultas de estado usam sempre `HL_ACCOUNT_ADDRESS`, nunca o endereço do agente.
- **Limites da API (por IP):** máx. 10 endereços únicos em assinaturas WebSocket
  de usuário; 1200 de peso REST/min (`clearinghouseState` = 2; `allMids` = 2;
  `meta`, `activeAssetData` = 20; `userFills` = 20+).
- **Limite por endereço:** 1 ação por US$1 negociado (buffer inicial de 10.000).
- **Ordens:** notional mínimo de US$10. Tamanho arredondado a `szDecimals`. Preço com
  até 5 algarismos significativos e no máx. `6 - szDecimals` casas decimais.
- **Uma posição líquida por moeda** na conta (sem modo hedge).
- **Testnet:** o faucet (1.000 USDC fictícios) exige depósito prévio na mainnet do mesmo endereço.

## 4. Abordagens consideradas

| Abordagem | Como funciona | Troca |
|---|---|---|
| **A. Posição-alvo com proporção travada** ✅ escolhida | Em cada abertura do líder grava-se a proporção (fatia ÷ patrimônio do líder). Alvo do líder = posição dele × proporção. O alvo da conta é a soma dos alvos, e o bot envia a diferença. | Um pouco mais de lógica, mas se autocorrige, fecha exato em zero e permite conferência periódica. |
| B. Replicar cada fill | Cada fill do líder vira uma ordem × fator. | Mais simples, mas um fill perdido ou rejeitado cria desvio permanente, e não há estado para conferir. |
| C. Só consulta periódica | Polling de posições a cada 2–3 s. | Mais robusto e sem limite de endereços, porém mais lento. O usuário preferiu tempo real. |

O usuário escolheu **A**, com detecção em tempo real mais conferência.

## 5. Decisões do usuário

1. **Vários líderes**, cada um com **% configurável** do seu capital (soma ≤ 100%).
2. **Tamanho proporcional ao capital.** Se o líder usa N% do patrimônio dele, você usa N% da fatia dele.
3. **Na partida, só copia o que vier depois.** Moedas em que o líder já estava posicionado
   ficam "ignoradas até zerar" para aquele líder.
4. **Conflito:** se um líder abre no lado oposto da posição líquida atual da conta
   (vinda de outro líder), a operação é pulada e a moeda fica "ignorada até zerar"
   para ele. Quando o conflito some, ele **não** entra. Só volta a ser seguido
   naquela moeda depois de zerar.
5. **Modos (`MODE`):** `simulacao` (padrão; não envia nada; capital fictício configurável;
   PnL a preços reais da mainnet) · `testnet` (envia na testnet, USDC fictício) ·
   `mainnet` (envia de verdade). **Os líderes são sempre lidos na mainnet.**
6. **Alavancagem:** copia a do líder na moeda, limitada ao teto. Modo cross/isolada igual ao do líder.
7. **Teto de alavancagem por moeda e na conta toda.** Se a exposição total ÷ patrimônio
   passaria do teto, a entrada é reduzida para caber, ou pulada se ficar < US$10.
8. **Lista de moedas** (permitidas e/ou bloqueadas).
9. **Stop diário (UTC):** se o patrimônio cair X% em relação ao início do dia, fecha
   tudo e encerra o bot.
10. **Execução a mercado** com IOC e slippage máximo configurável.
11. **Abaixo de US$10:** pula e registra.
12. **Conta exclusiva do bot.** Todo o saldo e todas as posições são do bot.
13. **Acompanhamento:** terminal, arquivo de log e histórico em SQLite.
14. **Latência:** WebSocket `userFills` para os líderes, sua conta via REST e conferência a cada ~10 s.
15. **O teto por moeda também limita o tamanho:** notional na moeda ≤ `teto_alavancagem_moeda` × fatia
    daquele líder (em USD). A proporção é gravada já reduzida.
16. **Nunca completar depois:** se um teto (de moeda ou de conta) cortou uma abertura ou um aumento,
    a proporção da perna é reduzida de vez. O bot nunca compra a diferença mais tarde.
17. **Mudanças perdidas** (WebSocket caiu, bot desligado), vistas só pela conferência ou na partida:
    uma abertura perdida vira `ignorada_ate_zerar`, e o bot nunca entra atrasado. Reduções e zeragens
    perdidas de pernas seguidas são sempre aplicadas.
18. **Depois do stop diário,** todas as pernas viram `ignorada_ate_zerar`. No dia seguinte o bot só copia aberturas novas.

## 6. Design

### 6.1 Componentes

```
config.toml ─┐
.env ────────┤
             ▼
        [Config] ──► [Engine (lógica pura, testável)] ◄── eventos
                         │  alvos por líder/moeda
                         ▼
                    [RiskGate] ──► [Executor]
                                     ├─ SimExecutor     (livro fictício)
                                     ├─ LiveExecutor    (testnet | mainnet via SDK Exchange)
[LeaderFeed]  WS userFills (mainnet) ──► eventos
[Reconciler]  a cada ~10s: clearinghouseState dos líderes + da conta
[Store]       SQLite: estado das pernas, ordens, eventos, patrimônio diário
[Log]         terminal + logs/hlbot.log (rotativo)
```

- **Engine** não faz I/O. Recebe "posição do líder X em moeda C mudou de a para b"
  mais o contexto (patrimônios, preços) e devolve decisões. É testado com pytest.
- **LeaderFeed** usa o `Info` do SDK com WebSocket na **mainnet** e assina `userFills`
  de cada líder (máx. 10). Descarta a primeira mensagem (`isSnapshot: true`). A posição
  do líder depois do fill vem de `startPosition ± sz` (lado `B`/`A`).
- **Reconciler** consulta `clearinghouseState` de cada líder (mainnet) e da conta (rede de
  execução) a cada ~10 s (configurável) e trata a posição real como verdade. Custo
  ≈ 11 × 2 × 6 = 132 de peso/min, bem abaixo do limite.
- **Executor:** mesma interface nos três modos. `SimExecutor` preenche no preço médio da
  mainnet ± slippage configurado mais a taxa taker estimada.

### 6.2 Modelo de estado

Para cada (líder, moeda) existe uma **perna** com um destes estados:
- `seguindo`: guarda `proporção` (tamanho da conta por unidade do líder) e `lado`.
- `ignorada_ate_zerar`: motivo é pré-existente, conflito, moeda bloqueada ou alavancagem/tamanho inviável.
- ausente (líder zerado na moeda).

**Abertura** (líder sai de 0 para ≠0):
1. Se a moeda não é permitida → `ignorada_ate_zerar`.
2. Se a posição líquida alvo da conta na moeda tem lado oposto → `ignorada_ate_zerar` (conflito).
3. `proporção = (fatia_% × patrimônio_conta) / patrimônio_líder`. O patrimônio do líder é
   `marginSummary.accountValue` do último `clearinghouseState`.
4. Aplica o teto por moeda e o teto de conta (6.3). Se o tamanho resultante for < US$10 → `ignorada_ate_zerar` (registrado).
5. Grava a perna `seguindo` com a proporção efetiva, já reduzida se for o caso
   (`proporção = tamanho_permitido / posição_líder`).

**Aumento ou redução** de perna `seguindo`: alvo = posição_líder × proporção.
Aumentos passam pelos dois tetos. Se forem cortados, a proporção é reduzida de vez para
`tamanho_permitido / posição_líder`, e o bot nunca completa depois. Reduções sempre passam.

**Origem do evento:** só eventos do WebSocket em tempo real podem **abrir** pernas.
Quando a conferência (ou a partida) encontra:
- o líder posicionado numa moeda sem perna → `ignorada_ate_zerar` (abertura perdida);
- uma perna seguida em que o líder reduziu ou zerou → aplica normalmente;
- uma perna seguida em que o líder aumentou → não persegue: a proporção passa a ser
  `posição_conta / posição_líder` (escolha minha, coerente com a regra 16);
- uma perna seguida com o líder do lado oposto → a perna é zerada na conta e a moeda fica
  `ignorada_ate_zerar` para esse líder.

**Virada** (long→short num único fill): trata como zeragem seguida de nova abertura, refazendo as checagens.

**Zeragem** (líder vai a 0): a perna sai. Uma perna `ignorada_ate_zerar` também sai,
e o líder volta a ser seguível na moeda.

**Alvo da conta na moeda** = soma dos alvos das pernas `seguindo`. Pela regra de conflito,
todas as pernas têm o mesmo lado. **Ordem** = alvo − posição real da conta, arredondado a `szDecimals`.
Diferenças < US$10 não são enviadas e ficam para a próxima mudança. Exceção: se o alvo
for 0, envia a ordem reduce-only de fechamento total, qualquer que seja o tamanho.

### 6.3 Risco

- **Alavancagem por moeda:** antes da primeira ordem numa moeda, lê `activeAssetData` do
  líder (mainnet) e chama `update_leverage(min(alav_líder, teto, maxLeverage_da_moeda),
  is_cross)` na conta. Com várias pernas na moeda, mantém a configuração da primeira
  (a HL não permite trocar cross/isolada com posição aberta).
- **Teto de tamanho por moeda:** a contribuição de cada perna na moeda tem que ser
  ≤ `teto_alavancagem_moeda` × (fatia_% × patrimônio_conta), em notional USD.
- **Teto de conta:** a soma do |notional| de todas as moedas depois da ordem ÷ patrimônio
  da conta tem que ser ≤ `teto_alavancagem_conta`. Se passar, reduz o aumento para caber.
- **Lista de moedas:** `permitidas` (vazia = todas) e `bloqueadas`.
- **Stop diário:** a referência é o patrimônio às 00:00 UTC, ou no primeiro start do dia se for depois. Ela é gravada em `estado.stop_ref` (`AAAA-MM-DD|patrimônio`) e mantida em reinícios no mesmo dia UTC (um restart não concede novo limite); valor corrompido é ignorado com aviso.
  Checado a cada atualização do patrimônio (reconciler e fills). Ao disparar: fecha todas as
  posições com reduce-only IOC (tenta de novo até zerar), marca todas as pernas como
  `ignorada_ate_zerar` (motivo: stop), grava `stop_dia = data` no SQLite e encerra. Uma nova partida no mesmo dia UTC é recusada.

### 6.4 Execução

- Ordem IOC limite em `preço_médio × (1 ± slippage_max)`, arredondada às regras de tick.
  Reduções usam `reduce_only`.
- Execução parcial ou rejeição é registrada. O reconciler corrige no ciclo seguinte.
- Uma ordem por moeda por vez (fila por moeda), para não duplicar envios.

### 6.5 Partida e reinício

1. Carrega `.env` (dotenv) e `config.toml`, e valida tudo. Se `HL_NETWORK` existir e não
   bater com a rede implicada por `MODE`, aborta.
2. No modo `mainnet`, mostra o resumo (líderes, fatias, travas) e exige que o usuário digite `CONFIRMO`.
3. Carrega as pernas do SQLite. Para cada líder, lê `clearinghouseState`:
   - moeda com posição e sem perna salva → `ignorada_ate_zerar` (pré-existente);
   - perna salva e líder zerado → alvo 0.
4. Reconcilia a conta com os alvos e depois assina os WebSockets.
5. Se o WebSocket cair, reconecta com backoff. Ao voltar, roda um reconcile antes de
   confiar nos eventos.

### 6.6 Configuração (`config.toml`)

```toml
[capital]
simulacao_usd = 1000          # só no modo simulacao

[[lideres]]
nome = "alpha"
endereco = "0x..."
fatia_pct = 30

[risco]
teto_alavancagem_moeda = 5
teto_alavancagem_conta = 3
stop_diario_pct = 5
moedas_permitidas = []         # vazio = todas
moedas_bloqueadas = []

[execucao]
slippage_max_pct = 1.0
reconcile_s = 10
```

### 6.7 Registro

- Terminal e `logs/hlbot.log` (rotativo), com um nível por mensagem. Nunca registrar
  segredos, nem por acidente (sem dump de objetos de configuração com a chave).
- SQLite `data/hlbot.db` com as tabelas `pernas`, `eventos_lider`, `decisoes`
  (copiada/pulada e motivo), `ordens` (enviada, resposta, preço e tamanho executados),
  `patrimonio` (snapshots) e `estado` (stop_dia etc.).
- No modo simulacao, o livro fictício (posições, PnL realizado/não realizado) também fica no SQLite.

### 6.8 Como rodar

```powershell
.\.venv\Scripts\python.exe -m hlbot
```

Roda em primeiro plano no PowerShell. Ctrl+C encerra limpo, sem fechar posições.

## 7. Escolhas minhas (corrija se quiser)

- Só o dex principal de perps. Moedas HIP-3 do líder são ignoradas.
- Patrimônio do líder = `accountValue` de perps dele. Se o líder usa conta unificada com
  colateral em spot, a proporção pode ficar distorcida (o builder deve avaliar `spotClearinghouseState`).
- Funding não entra no PnL da simulação.
- Confirmação `CONFIRMO` no modo mainnet.
- Ctrl+C não fecha posições.
- Diferenças < US$10 se acumulam até passar do mínimo.
- Um arquivo SQLite por modo (`data/hlbot-simulacao.db` etc.), para que testes não contaminem o estado real.
- As ordens na testnet usam os preços da própria testnet (o livro onde executam). A mainnet só fornece os eventos dos líderes.
- Num aumento perdido, o bot não persegue: a proporção se ajusta à posição atual da conta.
- Python puro, com dependências mínimas: SDK, python-dotenv, `tomllib` (stdlib) e pytest.

## 8. Deixado para o builder

- Layout dos módulos dentro de `hlbot/`, nomes de funções e esquema exato do SQLite.
- Estratégia de backoff e reconexão do WebSocket.
- Verificar na testnet: ordens reduce-only abaixo de US$10, `update_leverage` com
  posição aberta, e os campos exatos de `userFills` (`startPosition`, `dir`).
- Testes: o Engine e o RiskGate com pytest (casos: abertura, aumento, redução, virada,
  conflito, pré-existente, teto de conta, mínimo, stop). Executores testados com mocks.

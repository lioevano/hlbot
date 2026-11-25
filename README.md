# hlbot — copy trading de perpétuos na Hyperliquid

Bot local (Windows/PowerShell) que acompanha de 1 a 10 traders "líderes" da
mainnet da Hyperliquid e copia as posições de perpétuos deles para a sua conta,
com tamanho proporcional ao capital e travas de risco.

## O que o bot faz

- Lê as posições dos líderes na **mainnet** (WebSocket `userFills` em tempo real
  e conferência por REST a cada `reconcile_s` segundos).
- Cada líder recebe uma **fatia** do seu capital (`fatia_pct`; a soma não pode
  passar de 100%). Se o líder usa N% do patrimônio dele, você usa N% da fatia dele.
- **Entra na posição atual do líder.** Ao ligar, o bot abre a posição que cada
  líder tem agora em cada moeda, na proporção da fatia: posição do líder ×
  (fatia × seu patrimônio ÷ patrimônio do líder), cortada pelos tetos. O mesmo vale
  para uma moeda que o líder abrir enquanto o bot está desligado ou com o
  WebSocket caído (entra na conferência seguinte).
  - Os tetos são aplicados na ordem dos líderes no `config.toml`: com a conta
    perto do teto, os primeiros ficam com o espaço.
  - O preço de entrada é o de agora, não o do líder.
- Depois de entrar, **segue as mudanças**:
  - Aumento visto pelo WebSocket: compra Δ × proporção do momento (com tetos).
    Um aumento visto só na conferência não é perseguido.
  - Redução: vende na mesma proporção da redução do líder. Só zera quando o líder
    zerar.
- **Perna em 0** (stop diário, `fechar`, ordem não executada, conflito, moeda
  bloqueada ou sem preço): na próxima mudança do líder naquela moeda, ou na
  próxima partida do bot, entra de novo na posição atual dele.
- **Conflito:** se a conta está do lado oposto na moeda (por causa de outro
  líder), a entrada ou o aumento daquele líder é pulado; ele tenta de novo na
  próxima mudança.
- Ordens a mercado (IOC) com slippage máximo configurável. Diferenças abaixo de
  US$10 não são enviadas (exceto o fechamento total, que sempre vai): elas se
  acumulam no alvo e saem quando a soma passar de US$10.
- Só o dex principal de perpétuos: spot, HIP-3 e vaults são ignorados.

## Os três modos

O modo vem da variável `MODE` do `.env`. Se `MODE` estiver ausente ou vazia, o
padrão é **`simulacao`**.

| Modo | O que faz |
|---|---|
| `simulacao` | Não envia nenhuma ordem. Usa um livro fictício com o capital de `[capital] simulacao_usd`, preços reais da mainnet, slippage e taxa estimados. Não precisa de chave. |
| `testnet` | Envia ordens reais na **testnet** (USDC fictício). Líderes continuam lidos na mainnet. |
| `mainnet` | Envia ordens **reais**. Mostra o resumo e exige que você digite `CONFIRMO` na partida. |

Suba de nível só quando o anterior estiver funcionando: `simulacao` → `testnet`
→ `mainnet`. Cada modo usa seu próprio banco (`data/hlbot-<modo>.db`), então o
estado de um não contamina o outro.

Para **forçar a simulação** numa sessão do PowerShell, independentemente do
`.env`:

```powershell
$env:MODE = "simulacao"
```

Isso funciona porque o `python-dotenv` não sobrescreve variáveis de ambiente que
já existem. Para voltar ao valor do `.env`, feche o terminal ou rode
`Remove-Item Env:MODE`.

### Variáveis do `.env`

Coloque o arquivo `.env` na raiz do projeto (ele é ignorado pelo git). Nomes:

- `MODE` — `simulacao` (padrão), `testnet` ou `mainnet`.
- `HL_NETWORK` — opcional, `testnet` ou `mainnet`. Se existir e divergir do
  `MODE` (fora da simulação), o bot aborta.
- `HL_ACCOUNT_ADDRESS` — endereço da conta que recebe as posições
  (obrigatório em `testnet` e `mainnet`).
- `HL_API_SECRET_KEY` — chave de uma **API wallet** (agente) que assina em nome
  de `HL_ACCOUNT_ADDRESS` (obrigatória em `testnet` e `mainnet`).

Na simulação nenhuma das duas últimas é necessária. Nunca cole a chave em
`config.toml`, no chat ou em logs.

## Instalação

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Para rodar os testes (opcional):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## Configuração (`config.toml`)

Crie o arquivo a partir do exemplo (`config.toml` é ignorado pelo git):

```powershell
Copy-Item config.example.toml config.toml
```

Edite e troque o endereço de exemplo (`0x000...000`) pelos endereços reais dos
líderes que você quer seguir. Chaves:

- `[capital] simulacao_usd` — capital fictício, só no modo `simulacao`.
- `[[lideres]]` — de 1 a 10 blocos, cada um com `nome`, `endereco` (0x + 40
  hex) e `fatia_pct` (maior que 0 e até 100; soma de todos ≤ 100).
- `[risco] teto_alavancagem_moeda` — alavancagem máxima por moeda. A alavancagem
  usada é a do líder, limitada a este teto e ao máximo da moeda. Também limita o
  tamanho: a exposição de uma perna fica ≤ teto × (fatia × patrimônio da conta).
- `[risco] teto_alavancagem_conta` — exposição total ÷ patrimônio. Se uma entrada
  estourar o teto, ela é reduzida para caber (ou pulada se ficar abaixo de US$10).
- `[risco] stop_diario_pct` — se o patrimônio cair esse % em relação à referência
  do dia (UTC), o bot fecha tudo e encerra.
- `[risco] moedas_permitidas` (vazio = todas) e `moedas_bloqueadas`.
- `[execucao] slippage_max_pct` — slippage máximo das ordens a mercado.
- `[execucao] reconcile_s` — intervalo da conferência (padrão 10 s).
- `[execucao] sim_slippage_pct` e `sim_taxa_pct` — slippage e taxa taker
  estimados na simulação.
- `[execucao] arredondar_min_usd` — opcional, de 0 a menos de 10 (padrão 0 =
  desligado). Feito para contas pequenas, em que quase toda cópia fica abaixo do
  mínimo de US$10 da Hyperliquid. Um aumento numa moeda (somando todos os
  líderes) entre esse valor e US$10 vira uma ordem de US$10 no preço-limite.
  - Copia mais que o proporcional: até o dobro naquela moeda (com 5, uma cópia
    de US$5 vira US$10).
  - Respeita os tetos de moeda e de conta. Só o colchão do slippage máximo e um
    passo de tamanho da moeda podem passar do teto da moeda.
  - Reduções nunca arredondam. A sobra fica aberta até o líder reduzir o
    bastante para uma ordem de US$10, ou zerar.

## Como rodar

Em primeiro plano, no PowerShell, na raiz do projeto:

```powershell
.\.venv\Scripts\python.exe -m hlbot
```

Na partida o bot carrega as pernas salvas, lê os líderes, confere a conta e só
então começa a ouvir os eventos.

### Ctrl+C

Encerra o bot de forma limpa e **não fecha posições** (para isso, use o comando
`fechar` abaixo). O log mostra
"Encerrado sem fechar posições". As posições abertas continuam na conta; ao
subir de novo, o bot retoma a partir do que está salvo no banco.

### Fechar todas as posições (`fechar`)

Primeiro pare o bot com Ctrl+C. Depois, no mesmo modo (`MODE` do `.env`):

```powershell
.\.venv\Scripts\python.exe -m hlbot fechar
```

O comando lista as posições abertas da conta e pede que você digite `FECHAR`.
Com a confirmação, envia ordens a mercado reduce-only (mesmo slippage máximo do
bot) e repete até 5 rodadas, com 2 s entre elas, até a conta zerar. Também põe
todas as pernas com tamanho 0. Atenção: quando o bot subir de novo, ele entra
outra vez nas posições atuais dos líderes (é a regra de partida). Se não houver
posições, nada é enviado.

Saída `0` quando a conta zerou (ou já estava zerada). Saída `1` se você não
digitou `FECHAR`, se a conta não pôde ser lida ou se sobrou posição aberta.
Nesse caso, confira o log e o site da Hyperliquid.

### Atualizar os líderes (`lideres`)

```powershell
.\.venv\Scripts\python.exe -m hlbot lideres
```

Baixa o leaderboard público da Hyperliquid (mainnet) e escolhe os 10 de maior PnL
em dólares nos últimos 30 dias entre as contas com patrimônio acima de US$50 mil,
PnL positivo em 7 e em 30 dias e entre 10 e 500 fills nos últimos 7 dias (acima
disso costuma ser robô ou market maker; o filtro
também fica escrito no topo do `config.toml`). Mostra quem **fica**, quem
**entra** e quem **sai** e só grava depois que você digitar `ATUALIZAR`. Não usa o
`.env` e funciona em qualquer modo.

- O `config.toml` anterior fica salvo em `config.toml.bak`. Só os blocos
  `[[lideres]]` e o comentário acima deles mudam; o resto do arquivo fica igual.
- Cada líder recebe a mesma fatia (10% com 10 líderes).
- A API limita o número de consultas (erro 429). O comando espera e tenta de novo
  (até cerca de 2 min por conta). Se ainda falhar, cancela sem alterar o
  `config.toml`; rode de novo depois de alguns minutos.
- Quem continua mantém o nome. Quem entra recebe um nome tirado do endereço
  (8 primeiros dígitos), para nunca herdar a perna de outro líder.
- Reinicie o bot depois. Na partida, as pernas de quem saiu são apagadas e as
  posições copiadas dele são fechadas (posição sem perna), e o bot entra nas
  posições atuais dos líderes novos.
- É um filtro mecânico, não recomendação de investimento. Confira os endereços
  antes de usar com dinheiro real.

### Códigos de saída

- `0` — encerrado normalmente (Ctrl+C).
- `1` — erro de configuração (mensagem "Erro de configuração: ..."), falha ao
  preparar o bot ou ao consultar preços/conta na partida, patrimônio da conta 0
  ou ilegível na partida, ou `CONFIRMO` não digitado no modo `mainnet`.
- `2` — o stop diário já disparou hoje (UTC); a partida é recusada até o dia
  seguinte.
- `3` — o stop diário disparou nesta execução: o bot fechou as posições e
  encerrou.

### Stop diário

A referência é o patrimônio às 00:00 UTC (ou o do primeiro start do dia, se este for depois) e é mantida ao reiniciar no mesmo dia UTC. Ao disparar, o bot fecha todas as
posições (reduce-only), põe todas as pernas com tamanho 0, grava o dia no banco
e encerra com código 3. No dia seguinte (UTC) ele volta a rodar sem reabrir o que
foi fechado e entra nas posições atuais dos líderes, como em qualquer partida.

O patrimônio é o valor da conta de perps; em contas unificadas (ou portfolio
margin) soma-se o USDC spot, que é a garantia dos perps. Uma leitura 0 ou
inválida durante a execução não dispara o stop (só gera um aviso no log).

## Onde ficam os arquivos

- Log: `logs\hlbot.log` (rotativo; também aparece no terminal). Segredos são
  mascarados.
- Banco SQLite: `data\hlbot-simulacao.db`, `data\hlbot-testnet.db` ou
  `data\hlbot-mainnet.db`, conforme o modo. Tabelas: `pernas`, `eventos_lider`,
  `decisoes`, `ordens`, `patrimonio` e `estado`.

## Aviso sobre o faucet da testnet

O faucet da testnet da Hyperliquid (1.000 USDC fictícios) **exige um depósito
prévio na mainnet do mesmo endereço**. Sem esse depósito, a conta da testnet
fica sem saldo e o modo `testnet` não tem com o que operar.

## Avisos

- Use uma conta **exclusiva** do bot: todo o saldo e todas as posições dela são
  tratados como do bot, e posições sem perna correspondente são fechadas.
- Em `mainnet` as ordens são reais e há risco de perda. O bot não é conselho de
  investimento e não avalia líderes: os endereços são escolha sua.

# Seguir o delta do líder sem esperar zerar — design curto

**Data:** 2026-11-25 · **Altera:** `2026-11-24-copy-trading-design.md` (regras de "ignorar até zerar")

## Por quê
Os líderes quase nunca zeram a posição. Com a regra "ignorada até zerar", toda moeda cuja
abertura o bot não viu (posição pré-existente, abertura perdida, abaixo de US$10, ordem não
executada, pós-stop, pós-`fechar`, conflito) ficava parada para sempre.

## Regra nova
- Toda perna (líder × moeda) **segue**. Quando o bot não copiou a abertura, a perna nasce
  seguindo com **tamanho 0** (ratio 0) em vez de "ignorada até zerar". Motivos: pré-existente,
  perdida, não executada, virada vista fora do WS, stop, fechar,
  conflito, moeda bloqueada/indisponível.
- **Aumento do líder visto pelo WS:** acréscimo = Δ × (fatia × patrimônio da conta ÷ patrimônio
  do líder), proporção calculada **no momento** (decisão do Claude: antes usava a proporção
  travada na abertura; uma perna de tamanho 0 não tem proporção). Tetos por moeda e da conta
  continuam cortando.
- **Aumento visto fora do WS (conferência/partida):** não persegue (inalterado).
- **Redução:** proporcional à redução do líder (escolha do usuário). Perna de tamanho 0 fica 0.
- **Zeragem do líder:** a perna sai (inalterado). **Virada pelo WS:** abertura nova (inalterado).
- **Conflito** (alvo líquido da moeda no lado oposto ao da perna): pula **só esse aumento**.
- **Moeda bloqueada/indisponível, preço ou patrimônio inválido:** pula o aumento.
- **Abaixo de US$10:** o alvo guarda o tamanho; a ordem sai quando a diferença acumulada passa
  do mínimo (o `plan_order` já não envia menos de US$10).
- Stop diário: zera as pernas (tamanho 0) e continua bloqueando o resto do dia UTC.
- Pernas gravadas como `ignorada_ate_zerar` passam a valer como seguindo com tamanho 0 ao
  carregar.

## Abordagens
- **Redução proporcional (escolhida):** preserva o modelo alvo = posição do líder × ratio;
  zera só quando o líder zerar.
- Delta absoluto com piso em 0: espelha quantidades, mas qualquer redução maior que o copiado
  zera a perna mesmo com o líder posicionado. Rejeitada pelo usuário.

## Fica com o construtor
Nomes de decisão/motivo nos logs; o estado `IGNORADA` pode continuar no enum só para ler
bancos antigos.

## Atualização: entrar na posição atual (2026-11-25)
Na testnet, só o delta gerava centavos (fatia de US$100 contra líderes de milhões),
e nenhuma ordem chegava a US$10. O usuário escolheu **entrar na posição atual**:
- Abertura vista fora do WS (partida, conferência) entra na posição atual do líder ×
  proporção do momento, com tetos (antes: tamanho 0).
- Perna com tamanho 0 entra na posição atual na próxima mudança do líder, ou na partida
  mesmo sem mudança (pós-stop no dia seguinte, pós-`fechar`).
- Virada de lado vista fora do WS entra no lado novo.
- A conferência pode comprar as moedas que tiveram entrada nela; aumentos de pernas
  já ativas vistos fora do WS continuam não perseguidos.

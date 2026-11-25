# Seguir o delta sem zerar — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Trocar "ignorada até zerar" por "seguindo com tamanho 0", copiando os aumentos seguintes do líder (vistos pelo WS) e reduzindo proporcionalmente.

**Architecture:** Mudança concentrada em `hlbot/engine.py` (lógica pura): toda perna fica `SEGUINDO`; o que antes virava `IGNORADA` vira ratio 0; aumentos WS usam proporção fresca com tetos e pulam em conflito/moeda bloqueada. `app.py` só troca a chamada de stop/fechar.

**Tech Stack:** Python 3, pytest.

**Spec:** `docs/superpowers/specs/2026-11-25-delta-sem-zerar-design.md`

## Global Constraints
- `MIN_NOTIONAL = 10.0`; nenhuma ordem abaixo disso, exceto reduce-only de fechamento (inalterado).
- Aumento só é copiado com `Source.WS`; fora do WS: `ratio = atual / |nova_pos|` (não persegue).
- Redução: alvo = `leader_pos × ratio` com ratio travado (proporcional).
- Proporção de aumento: `fatia_pct / 100 × account_equity / leader_equity` no momento do evento.
- Tetos: `coin_cap_notional` e `account_room_notional` continuam cortando o acréscimo.
- Estado `ignorada_ate_zerar` em banco antigo → carregado como `SEGUINDO`, ratio 0.

## Review Focus
- Perna de tamanho 0 recebe aumento WS com patrimônio do líder 0 ou ausente → pula, sem dividir por zero.
- Aumento WS no lado oposto do alvo líquido da moeda → pula só esse aumento; a perna continua seguindo.
- Após o stop diário e reinício no dia seguinte → pernas em 0 não reabrem posições sozinhas.
- Acréscimos abaixo de US$10 acumulam; a conferência (sem aumento) não encolhe alvo abaixo do mínimo.
- Banco antigo com `ignorada_ate_zerar` carrega sem erro e é regravado como seguindo.

---

### Task 1: Engine sem "ignorar até zerar"

**Files:**
- Modify: `hlbot/engine.py`
- Modify: `hlbot/app.py` (chamadas de `mark_all_ignored`)
- Test: `tests/test_engine.py`, `tests/test_app.py`

**Interfaces:**
- Produces: `Engine.zerar_pernas(reason: str) -> None` (substitui `mark_all_ignored`): ratio 0, `reason` gravado, estado `SEGUINDO`.
- `Engine.__init__` converte `IGNORADA` → `SEGUINDO` com ratio 0 e marca suja.
- `_open` com fonte ≠ WS, moeda indisponível/bloqueada, patrimônio/preço inválido ou conflito → perna `SEGUINDO` ratio 0, decisão `acompanhar` com o motivo.
- `_open` abaixo do mínimo → perna com o tamanho calculado (acumula), decisão `seguir`.
- Aumento WS: acréscimo = Δ × proporção fresca; pula (ratio = atual/|nova|) com motivo `conflito`, `moeda_bloqueada`, `moeda_indisponivel`, `patrimonio_invalido`, `preco_invalido`.
- Virada fora do WS → ratio 0 no lado novo, decisão `acompanhar` `virada_perdida`.
- `shrink_to_actual` → ratio 0 em vez de `IGNORADA` (motivo `nao_executado`).

- [ ] **Step 1: Escrever testes que falham** em `tests/test_engine.py`:
  `test_pre_existente_copia_aumento_ws` (líder 10 na partida → perna ratio 0; WS 12 → alvo = 2 × proporção),
  `test_reducao_proporcional_de_perna_parcial` (alvo 2r com líder 12 → líder 6 → alvo 1r),
  `test_conflito_pula_so_o_aumento`, `test_aumento_ws_com_patrimonio_lider_zero_pula`,
  `test_banco_antigo_ignorada_vira_seguindo_zero`, `test_zerar_pernas`.
- [ ] **Step 2:** `.venv\Scripts\python.exe -m pytest tests/test_engine.py -q` → FAIL.
- [ ] **Step 3:** Implementar em `engine.py`; trocar `mark_all_ignored` por `zerar_pernas` em `app.py`; ajustar testes antigos que esperavam `IGNORADA`.
- [ ] **Step 4:** `.venv\Scripts\python.exe -m pytest -q` → tudo PASS.
- [ ] **Step 5:** README (seção "O que o bot faz", stop, `fechar`) descreve a regra nova; commit.

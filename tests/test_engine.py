import pytest

from hlbot.config import Leader, RiskConfig
from hlbot.engine import MIN_NOTIONAL, Ctx, Engine, plan_order
from hlbot.models import CoinInfo, Leg, LegState, OrderIntent, Source

WS, REC, START = Source.WS, Source.RECONCILE, Source.STARTUP
BTC = CoinInfo("BTC", 3, 40, False)
LIDERES = (
    Leader("A", "0x" + "a" * 40, 50.0),
    Leader("B", "0x" + "b" * 40, 30.0),
)


def risco(permitidas=(), bloqueadas=()):
    return RiskConfig(5.0, 3.0, 5.0, frozenset(permitidas), frozenset(bloqueadas))


def ctx(acc_eq=1000.0, leader_eq=10000.0, px=100.0, coin_info=BTC, total=0.0):
    return Ctx(acc_eq, leader_eq, px, coin_info, total)


def engine(**kw):
    return Engine(risco(**kw), LIDERES)


def leg(e, leader, coin="BTC"):
    pernas = [l for l in e.legs_for(coin) if l.leader == leader]
    assert len(pernas) == 1
    return pernas[0]


def test_min_notional():
    assert MIN_NOTIONAL == 10.0


def test_abertura_proporcional():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx())
    assert len(ds) == 1 and ds[0].action == "seguir"
    l = leg(e, "A")
    assert l.state == LegState.SEGUINDO
    assert l.ratio == pytest.approx(0.05)
    assert l.side == 1
    assert e.target("BTC") == pytest.approx(0.5)
    assert e.coins() == {"BTC"}


def test_pre_existente_segue_com_tamanho_zero():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, START, ctx())
    assert ds[0].action == "acompanhar" and ds[0].reason == "pre_existente"
    l = leg(e, "A")
    assert l.state == LegState.SEGUINDO and l.ratio == 0 and l.reason == "pre_existente"
    assert e.target("BTC") == 0


def test_abertura_perdida_segue_com_tamanho_zero():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, REC, ctx())
    assert ds[0].reason == "perdida"
    assert leg(e, "A").state == LegState.SEGUINDO and leg(e, "A").ratio == 0
    assert e.target("BTC") == 0


def test_sem_perna_zero_nada():
    e = engine()
    assert e.on_leader_change("A", "BTC", 0, WS, ctx()) == []
    assert e.all_legs() == []


def test_pre_existente_copia_aumento_ws():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    ds = e.on_leader_change("A", "BTC", 12, WS, ctx())
    # acréscimo 2 × (0.5 × 1000 / 10000) = 0.1
    assert ds[0].reason == "aumento"
    assert e.target("BTC") == pytest.approx(0.1)
    assert leg(e, "A").leader_pos == 12


def test_reducao_proporcional_de_perna_parcial():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    e.on_leader_change("A", "BTC", 12, WS, ctx())  # alvo 0.1
    e.on_leader_change("A", "BTC", 6, REC, ctx(total=10))  # líder vendeu metade
    assert e.target("BTC") == pytest.approx(0.05)
    e.on_leader_change("A", "BTC", 0, WS, ctx(total=5))
    assert e.legs_for("BTC") == []


def test_aumento_fora_do_ws_em_perna_zero_nao_persegue():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    e.on_leader_change("A", "BTC", 20, REC, ctx())
    assert e.target("BTC") == 0
    assert leg(e, "A").leader_pos == 20


def test_aumento_ws_com_patrimonio_lider_zero_pula():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    ds = e.on_leader_change("A", "BTC", 12, WS, ctx(leader_eq=0))
    assert ds[0].reason == "aumento_pulado" and ds[0].detail == "patrimonio_invalido"
    assert e.target("BTC") == 0
    assert leg(e, "A").leader_pos == 12


def test_conflito():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.on_leader_change("B", "BTC", -10, WS, ctx(total=50))
    assert ds[0].reason == "conflito"
    assert leg(e, "B").state == LegState.SEGUINDO and leg(e, "B").ratio == 0
    assert e.target("BTC") == pytest.approx(0.5)


def test_conflito_pula_so_o_aumento():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "BTC", -10, WS, ctx(total=50))
    ds = e.on_leader_change("B", "BTC", -20, WS, ctx(total=50))  # A ainda comprado
    assert ds[0].reason == "aumento_pulado" and ds[0].detail == "conflito"
    assert e.target("BTC") == pytest.approx(0.5)
    e.on_leader_change("A", "BTC", 0, WS, ctx(total=50))
    e.on_leader_change("B", "BTC", -30, WS, ctx())  # sem conflito: copia o acréscimo
    assert e.target("BTC") == pytest.approx(-0.3)


def test_conflito_nao_reabre_o_que_ja_passou():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "BTC", -10, WS, ctx(total=50))
    e.on_leader_change("A", "BTC", 0, WS, ctx(total=50))
    assert e.target("BTC") == 0
    e.on_leader_change("B", "BTC", -8, REC, ctx())
    assert e.target("BTC") == 0


def test_mesmo_lado_soma():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "BTC", 10, WS, ctx(total=50))
    assert e.target("BTC") == pytest.approx(0.8)


def test_reducao_proporcional():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.on_leader_change("A", "BTC", 4, REC, ctx(total=50))
    assert ds[0].action == "ajustar"
    assert e.target("BTC") == pytest.approx(0.2)


def test_zeragem_exata():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.on_leader_change("A", "BTC", 0, WS, ctx(total=50))
    assert ds[0].action == "zerar"
    assert e.target("BTC") == 0.0
    assert e.legs_for("BTC") == []
    assert e.coins() == set()


def test_virada_ws():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("A", "BTC", -10, WS, ctx(total=50))
    l = leg(e, "A")
    assert l.state == LegState.SEGUINDO and l.side == -1
    assert e.target("BTC") == pytest.approx(-0.5)


def test_virada_ws_desconta_notional_da_perna_antiga():
    # conta no teto (3000 = 3x1000) só com a perna de A: a virada não pode ser
    # barrada pelo notional da própria perna que está saindo.
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("A", "BTC", -10, WS, ctx(total=50 + 2950))
    assert e.target("BTC") == pytest.approx(-0.5)


def test_virada_perdida():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.on_leader_change("A", "BTC", -10, REC, ctx(total=50))
    assert ds[0].reason == "virada_perdida"
    l = leg(e, "A")
    assert l.state == LegState.SEGUINDO and l.ratio == 0 and l.side == -1
    assert e.target("BTC") == 0
    e.on_leader_change("A", "BTC", -14, WS, ctx())
    assert e.target("BTC") == pytest.approx(-0.2)


def test_ignorada_virada_ws_reavalia():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    e.on_leader_change("A", "BTC", -10, WS, ctx())
    assert leg(e, "A").state == LegState.SEGUINDO
    assert e.target("BTC") == pytest.approx(-0.5)


def test_perna_zero_virada_nao_ws_continua_zero():
    e = engine()
    e.on_leader_change("A", "BTC", 10, START, ctx())
    e.on_leader_change("A", "BTC", -10, REC, ctx())
    assert leg(e, "A").ratio == 0
    assert leg(e, "A").side == -1
    assert e.target("BTC") == 0


def test_teto_moeda_corta_e_grava_ratio():
    e = engine()
    # ratio bruto 0.5*1000/1000 = 0.5 → 50 unid ($5000) > cap 5*0.5*1000 = $2500
    e.on_leader_change("A", "BTC", 100, WS, ctx(leader_eq=1000))
    assert leg(e, "A").ratio == pytest.approx(0.25)
    assert e.target("BTC") == pytest.approx(25)


def test_teto_conta_corta():
    e = engine()
    # desejado 5 unid ($500); room 3000 - 2900 = $100 → 1 unid
    e.on_leader_change("A", "BTC", 100, WS, ctx(total=2900))
    assert leg(e, "A").ratio == pytest.approx(0.01)
    assert e.target("BTC") == pytest.approx(1)


def test_abaixo_minimo_acumula():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 0.1, WS, ctx())
    assert ds[0].reason == "abertura" and "acumula" in ds[0].detail
    assert e.target("BTC") == pytest.approx(0.005)
    assert plan_order("BTC", e.target("BTC"), 0, 100, 3) is None  # $0.50: não envia
    e.on_leader_change("A", "BTC", 3.1, WS, ctx())  # +3 × 0.05 = 0.15
    assert e.target("BTC") == pytest.approx(0.155)
    assert plan_order("BTC", e.target("BTC"), 0, 100, 3) is not None


def test_conta_cheia_segue_com_tamanho_zero():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx(total=3000))
    assert ds[0].reason == "abertura" and "teto_conta" in ds[0].detail
    assert e.target("BTC") == 0
    assert leg(e, "A").state == LegState.SEGUINDO


def test_nunca_completa():
    e = engine()
    e.on_leader_change("A", "BTC", 100, WS, ctx(leader_eq=1000))
    assert e.target("BTC") == pytest.approx(25)  # cortado (desejado 50)
    # mais espaço: conta dobrou (cap $5000, room $3500)
    e.on_leader_change("A", "BTC", 120, WS, ctx(acc_eq=2000, leader_eq=1000, total=2500))
    # só o novo acréscimo, na proporção de agora: 20 × (0.5 × 2000 / 1000) = 20 → 45
    # (não completa o corte antigo: não vai a 120 × 1.0 = 120 nem a 50 + 20)
    assert e.target("BTC") == pytest.approx(45)
    assert leg(e, "A").ratio == pytest.approx(45 / 120)


def test_aumento_ws_cortado_pelo_teto_moeda():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())  # 0.5 unid, cap 25 unid
    e.on_leader_change("A", "BTC", 1000, WS, ctx(total=50))  # desejado 50 unid
    assert e.target("BTC") == pytest.approx(25)
    assert leg(e, "A").ratio == pytest.approx(0.025)


def test_aumento_ws_cortado_pela_conta():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())  # 0.5 unid
    e.on_leader_change("A", "BTC", 20, WS, ctx(total=2980))  # room $20 → +0.2
    assert e.target("BTC") == pytest.approx(0.7)
    assert leg(e, "A").ratio == pytest.approx(0.035)


def test_aumento_ws_sem_corte():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.on_leader_change("A", "BTC", 20, WS, ctx(total=50))
    assert ds[0].action == "ajustar"
    assert e.target("BTC") == pytest.approx(1.0)
    assert leg(e, "A").ratio == pytest.approx(0.05)


def test_aumento_perdido_nao_persegue():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("A", "BTC", 20, REC, ctx(total=50))
    assert e.target("BTC") == pytest.approx(0.5)
    assert leg(e, "A").leader_pos == 20


def test_sem_mudanca_nao_decide():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    assert e.on_leader_change("A", "BTC", 10, REC, ctx(total=50)) == []


def test_moeda_indisponivel():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx(coin_info=None))
    assert ds[0].reason == "moeda_indisponivel"
    assert leg(e, "A").state == LegState.SEGUINDO and leg(e, "A").ratio == 0


def test_moeda_bloqueada():
    e = engine(bloqueadas=("BTC",))
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx())
    assert ds[0].reason == "moeda_bloqueada"
    e2 = engine(permitidas=("ETH",))
    assert e2.on_leader_change("A", "BTC", 10, WS, ctx())[0].reason == "moeda_bloqueada"


def test_patrimonio_lider_zero():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx(leader_eq=0))
    assert ds[0].reason == "patrimonio_invalido"
    ds = e.on_leader_change("B", "BTC", 10, WS, ctx(acc_eq=0))
    assert ds[0].reason == "patrimonio_invalido"
    assert e.target("BTC") == 0


def test_preco_invalido_sem_divisao_por_zero():
    e = engine()
    ds = e.on_leader_change("A", "BTC", 10, WS, ctx(px=0))
    assert ds[0].action == "acompanhar" and ds[0].reason == "preco_invalido"
    ds = e.on_leader_change("A", "BTC", 12, WS, ctx(px=0))
    assert ds[0].detail == "preco_invalido"
    assert e.target("BTC") == 0


def test_lider_desconhecido():
    e = engine()
    with pytest.raises(ValueError):
        e.on_leader_change("Z", "BTC", 10, WS, ctx())


def test_shrink_to_actual():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    ds = e.shrink_to_actual("BTC", 0.2)
    assert len(ds) == 1
    assert e.target("BTC") == pytest.approx(0.2)
    assert leg(e, "A").ratio == pytest.approx(0.02)
    ds = e.shrink_to_actual("BTC", 0)
    assert ds[0].reason == "nao_executado"
    assert leg(e, "A").state == LegState.SEGUINDO and leg(e, "A").ratio == 0
    assert leg(e, "A").reason == "nao_executado"
    assert e.target("BTC") == 0


def test_shrink_nao_mexe_quando_maior_ou_oposto():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    assert e.shrink_to_actual("BTC", 0.6) == []
    assert e.shrink_to_actual("BTC", -0.2) == []
    assert e.target("BTC") == pytest.approx(0.5)
    assert e.shrink_to_actual("ETH", 0) == []


def test_shrink_duas_pernas():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "BTC", 10, WS, ctx(total=50))
    e.shrink_to_actual("BTC", 0.4)  # fator 0.5
    assert e.target("BTC") == pytest.approx(0.4)
    assert leg(e, "A").ratio == pytest.approx(0.025)
    assert leg(e, "B").ratio == pytest.approx(0.015)


def test_zerar_pernas():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "ETH", 10, START, ctx())
    e.zerar_pernas("stop")
    assert all(l.state == LegState.SEGUINDO and l.ratio == 0 and l.reason == "stop"
               for l in e.all_legs())
    assert len(e.all_legs()) == 2
    assert e.target("BTC") == 0
    e.on_leader_change("A", "BTC", 14, WS, ctx())  # copia o próximo aumento
    assert e.target("BTC") == pytest.approx(0.2)


def test_banco_antigo_ignorada_vira_seguindo_zero():
    pernas = {("A", "BTC"): Leg("A", "BTC", LegState.IGNORADA, 1, 0.05, 10.0, "stop")}
    e = Engine(risco(), LIDERES, pernas)
    l = leg(e, "A")
    assert l.state == LegState.SEGUINDO and l.ratio == 0
    assert [x.state for x in e.dirty_legs()] == [LegState.SEGUINDO]


def test_dirty_e_removed():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    sujas = e.dirty_legs()
    assert [(l.leader, l.coin) for l in sujas] == [("A", "BTC")]
    assert e.dirty_legs() == []
    assert e.removed_legs() == []
    e.on_leader_change("A", "BTC", 0, WS, ctx(total=50))
    assert e.dirty_legs() == []
    assert e.removed_legs() == [("A", "BTC")]
    assert e.removed_legs() == []


def test_dirty_virada_nao_fica_removida():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.dirty_legs()
    e.on_leader_change("A", "BTC", -10, WS, ctx(total=50))
    assert [l.side for l in e.dirty_legs()] == [-1]
    assert e.removed_legs() == []


def test_dirty_mark_all_e_shrink():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.dirty_legs()
    e.shrink_to_actual("BTC", 0.2)
    assert len(e.dirty_legs()) == 1
    e.zerar_pernas("stop")
    assert e.dirty_legs()[0].reason == "stop"


def test_engine_carrega_pernas_e_nao_vaza_mutacao():
    pernas = {("A", "BTC"): Leg("A", "BTC", LegState.SEGUINDO, 1, 0.05, 10.0)}
    e = Engine(risco(), LIDERES, pernas)
    assert e.target("BTC") == pytest.approx(0.5)
    e.legs_for("BTC")[0].ratio = 99  # cópia: não altera o engine
    assert e.target("BTC") == pytest.approx(0.5)
    assert e.dirty_legs() == []


def test_plan_order_casos():
    assert plan_order("BTC", 0.5, 0, 100, 3) == OrderIntent("BTC", True, 0.5, False, True)
    assert plan_order("BTC", 0, 0.3, 100, 3) == OrderIntent("BTC", False, 0.3, True, False)
    assert plan_order("BTC", 0.55, 0.5, 100, 3) is None
    assert plan_order("BTC", 0, 0.001, 100, 3) == OrderIntent("BTC", False, 0.001, True, False)
    assert plan_order("BTC", -0.5, 0.3, 100, 3) == OrderIntent("BTC", False, 0.3, True, False)


def test_plan_order_outros():
    assert plan_order("BTC", 0.5, 0.5, 100, 3) is None
    assert plan_order("BTC", 0, 0, 100, 3) is None
    # redução do mesmo lado: reduce_only
    assert plan_order("BTC", 0.2, 0.5, 100, 3) == OrderIntent("BTC", False, 0.3, True, False)
    # short aumentando
    assert plan_order("BTC", -0.5, -0.2, 100, 3) == OrderIntent("BTC", False, 0.3, False, True)
    # short reduzindo
    assert plan_order("BTC", -0.2, -0.5, 100, 3) == OrderIntent("BTC", True, 0.3, True, False)
    # virada short→long: só fecha
    assert plan_order("BTC", 0.5, -0.3, 100, 3) == OrderIntent("BTC", True, 0.3, True, False)
    # arredondamento trunca
    assert plan_order("BTC", 0.5009, 0, 100, 3) == OrderIntent("BTC", True, 0.5, False, True)


# ---------- regressões da revisão ----------

X1 = CoinInfo("X", 1, 10, False)  # sz_decimals grosso


def test_abertura_usa_tamanho_arredondado_abaixo_minimo():
    # 3.8 * 0.05 = 0.19 ($11.40), mas só 0.1 ($6) é enviável → guarda 0.1, não envia
    e = engine()
    ds = e.on_leader_change("A", "X", 3.8, WS, ctx(px=60, coin_info=X1))
    assert "acumula" in ds[0].detail
    assert e.target("X") == pytest.approx(0.1)
    assert plan_order("X", e.target("X"), 0, 60, 1) is None


def test_abertura_grava_ratio_do_tamanho_arredondado():
    # 5 * 0.05 = 0.25 → enviável 0.2 ($12) → ratio 0.04, alvo 0.2
    e = engine()
    e.on_leader_change("A", "X", 5, WS, ctx(px=60, coin_info=X1))
    assert e.target("X") == pytest.approx(0.2)
    assert leg(e, "A", "X").ratio == pytest.approx(0.04)
    assert plan_order("X", e.target("X"), 0, 60, 1) == OrderIntent("X", True, 0.2, False, True)


def test_abertura_arredondamento_tolera_erro_de_float():
    # 0.35 * 2 em float não pode virar 0.6 ao truncar
    e = engine()
    e.on_leader_change("A", "X", 14, WS, ctx(px=60, coin_info=X1))  # 14 * 0.05 = 0.7
    assert e.target("X") == pytest.approx(0.7)


def test_plan_order_delta_sem_perder_lote():
    assert plan_order("BTC", 0.7, 0.4, 100, 3) == OrderIntent("BTC", True, 0.3, False, True)
    assert plan_order("BTC", 0.4, 0.7, 100, 3) == OrderIntent("BTC", False, 0.3, True, False)
    assert plan_order("BTC", -0.7, -0.4, 100, 3) == OrderIntent("BTC", False, 0.3, False, True)


# ---------- revisão final ----------


def test_shrink_corta_so_a_perna_do_lider():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())  # 0.5 (ratio 0.05)
    e.on_leader_change("B", "BTC", 10, WS, ctx(total=50))  # 0.3 (ratio 0.03)
    ds = e.shrink_to_actual("BTC", 0.5, leader="B")  # aumento de B rejeitado
    assert [(d.leader, d.reason) for d in ds] == [("B", "nao_executado")]
    assert leg(e, "A").ratio == pytest.approx(0.05)
    assert leg(e, "A").state == LegState.SEGUINDO
    assert leg(e, "B").ratio == 0 and leg(e, "B").reason == "nao_executado"
    e.on_leader_change("A", "BTC", 0, WS, ctx())
    assert e.target("BTC") == 0


def test_shrink_parcial_do_lider():
    e = engine()
    e.on_leader_change("A", "BTC", 10, WS, ctx())
    e.on_leader_change("B", "BTC", 10, WS, ctx(total=50))
    e.shrink_to_actual("BTC", 0.6, leader="B")  # B executou 0.1 de 0.3
    assert leg(e, "A").ratio == pytest.approx(0.05)
    assert leg(e, "B").ratio == pytest.approx(0.01)
    assert e.target("BTC") == pytest.approx(0.6)


def test_plan_order_residuo_lado_oposto_abaixo_minimo_fecha():
    assert plan_order("X", 0.05, -0.03, 100, 2) == OrderIntent("X", True, 0.03, True, False)


def test_shrink_lider_do_lado_oposto_usa_proporcional():
    legs = {
        ("A", "BTC"): Leg("A", "BTC", LegState.SEGUINDO, 1, 0.1, 10.0),  # +1.0
        ("B", "BTC"): Leg("B", "BTC", LegState.SEGUINDO, -1, 0.02, -5.0),  # -0.1
    }
    e = Engine(risco(), LIDERES, legs)
    assert e.target("BTC") == pytest.approx(0.9)
    e.shrink_to_actual("BTC", 0.8, leader="B")  # compra de B (redução do short) rejeitada
    assert e.target("BTC") == pytest.approx(0.8)
    assert leg(e, "B").state == LegState.SEGUINDO
    assert leg(e, "A").ratio == pytest.approx(0.1 * 0.8 / 0.9)

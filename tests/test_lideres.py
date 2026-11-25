from datetime import date
from pathlib import Path

import pytest

from hlbot.config import load_settings
from hlbot.lideres import Candidato, ConsultaFalhou, atualizar, escolher, nomes, ranquear, reescrever

ENV = {"MODE": "simulacao"}


def addr(i: int) -> str:
    return "0x" + f"{i:040x}"


def row(i, pl=1_000_000, pnl30=100_000, pnl7=1_000, total=500_000, vol30=20_000_000,
        vol7=5_000_000, roi30=0.1):
    return {
        "ethAddress": addr(i), "accountValue": str(pl),
        "windowPerformances": [
            ["day", {"pnl": "0", "roi": "0", "vlm": "0"}],
            ["week", {"pnl": str(pnl7), "roi": "0", "vlm": str(vol7)}],
            ["month", {"pnl": str(pnl30), "roi": str(roi30), "vlm": str(vol30)}],
            ["allTime", {"pnl": str(total), "roi": "0", "vlm": "0"}],
        ],
    }


def test_ranquear_filtra_e_ordena():
    rows = [
        row(1, pnl30=50_000),
        row(2, pnl30=200_000),
        row(3, pl=50_000),                    # não passa de US$50 mil
        row(4, pnl30=0),                      # PnL 30d não positivo
        row(5, pnl7=0),                       # PnL 7d não positivo
        {"ethAddress": "lixo"},               # linha quebrada
        row(6, pl=60_000, pnl30=10_000, total=-1, vol7=0, vol30=0, roi30=50),  # só os 3 contam
        row(7, pl=200_000_000, pnl30=300_000, vol30=9e10),  # sem teto de patrimônio
        row(8, pl=500_000, pnl30=200_000),    # empata em US$ com o 2: menor patrimônio
    ]
    assert [c.endereco for c in ranquear(rows)] == [
        addr(7), addr(2), addr(8), addr(1), addr(6)]


def test_escolher_exige_de_10_a_500_fills():
    cands = [Candidato(addr(i), 1e6, 1e5, 1e7, 1e6) for i in range(1, 6)]
    fills = {addr(1): 501, addr(2): 9, addr(3): 500}
    assert [(c.endereco, k) for c, k in escolher(cands, lambda e: fills.get(e, 10), n=2)] == [
        (addr(3), 500), (addr(4), 10)]


def test_escolher_tenta_de_novo_quando_a_api_recusa():
    cands = [Candidato(addr(1), 1e6, 1e5, 1e7, 1e6)]
    falhas = [RuntimeError("429"), RuntimeError("429")]
    esperas = []

    def fills(end):
        if falhas:
            raise falhas.pop()
        return 20

    assert escolher(cands, fills, espera=esperas.append)[0][1] == 20
    assert esperas == [5, 10]


def test_escolher_desiste_em_vez_de_pular_candidato():
    cands = [Candidato(addr(1), 1e6, 1e5, 1e7, 1e6)]

    def fills(end):
        raise RuntimeError("429")

    with pytest.raises(ConsultaFalhou):
        escolher(cands, fills, espera=lambda s: None)


def test_atualizar_com_api_recusando_nao_altera(tmp_path, monkeypatch, capsys):
    import hlbot.lideres
    monkeypatch.setattr(hlbot.lideres.time, "sleep", lambda s: None)
    p = write_config(tmp_path)
    original = p.read_text(encoding="utf-8")

    def fills(end):
        raise RuntimeError("429")

    rc = atualizar(p, baixar=lambda: [row(5)], fills_7d=fills, input_fn=lambda _: "ATUALIZAR")
    assert rc == 1 and p.read_text(encoding="utf-8") == original
    assert "não foi alterado" in capsys.readouterr().out


def test_nomes_mantem_quem_fica_e_nao_reusa_nome():
    atuais = {addr(1): "l01", addr(2): "l02"}
    novo = "0x" + "ab" * 20
    assert nomes([addr(2), novo], atuais) == ["l02", "abababab"]
    # quem sai não empresta o nome para quem entra
    assert "l01" not in nomes([novo], atuais)


CONFIG = """[capital]
simulacao_usd = 1000

# cabeçalho antigo
# segunda linha

# outro comentário solto
[[lideres]]
nome = "l01"
endereco = "{a1}"
fatia_pct = 50

[[lideres]]
nome = "l02"
endereco = "{a2}"
fatia_pct = 50

[risco]
teto_alavancagem_moeda = 5
teto_alavancagem_conta = 3
stop_diario_pct = 5
moedas_permitidas = []
moedas_bloqueadas = []

[execucao]
slippage_max_pct = 1.0
reconcile_s = 10
sim_slippage_pct = 0.05
sim_taxa_pct = 0.045
"""


def write_config(tmp_path: Path) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(CONFIG.format(a1=addr(1), a2=addr(2)), encoding="utf-8")
    return p


def test_reescrever_troca_so_os_lideres(tmp_path):
    p = write_config(tmp_path)
    novo = reescrever(p.read_text(encoding="utf-8"),
                      [("l02", addr(2)), ("x", addr(3)), ("y", addr(4))], 33.33,
                      date(2026, 11, 25))
    p.write_text(novo, encoding="utf-8")
    assert "cabeçalho antigo" not in novo and "solto" not in novo and "2026-11-25" in novo
    assert novo.count("escolhidos em") == 1
    assert "simulacao_usd = 1000\n\n# " in novo and "fatia_pct = 33.33\n\n[risco]" in novo
    s = load_settings(p, ENV)
    assert [(l.nome, l.endereco, l.fatia_pct) for l in s.lideres] == [
        ("l02", addr(2), 33.33), ("x", addr(3), 33.33), ("y", addr(4), 33.33)]
    assert s.risco.stop_diario_pct == 5 and s.capital_simulacao_usd == 1000


def test_atualizar_com_confirmacao_grava_e_faz_backup(tmp_path, capsys):
    p = write_config(tmp_path)
    original = p.read_text(encoding="utf-8")
    rows = [row(i, pnl30=100_000 + i) for i in range(2, 14)]  # 12 candidatos
    rc = atualizar(p, baixar=lambda: rows, fills_7d=lambda e: 30,
                   input_fn=lambda _: "ATUALIZAR", hoje=lambda: date(2026, 11, 25))
    assert rc == 0
    s = load_settings(p, ENV)
    assert len(s.lideres) == 10
    assert sum(l.fatia_pct for l in s.lideres) <= 100
    assert s.lideres[0].endereco == addr(13)
    assert ("l02", addr(2)) not in [(l.nome, l.endereco) for l in s.lideres]  # 12º: saiu
    assert (tmp_path / "config.toml.bak").read_text(encoding="utf-8") == original
    out = capsys.readouterr().out
    assert "sai   l01" in out and "sai   l02" in out


def test_atualizar_mantem_nome_de_quem_fica(tmp_path):
    p = write_config(tmp_path)
    rows = [row(1, pnl30=900_000), row(5)]
    atualizar(p, baixar=lambda: rows, fills_7d=lambda e: 30,
              input_fn=lambda _: "ATUALIZAR")
    s = load_settings(p, ENV)
    assert [l.nome for l in s.lideres] == ["l01", addr(5)[2:10]]
    assert [l.fatia_pct for l in s.lideres] == [50, 50]


def test_atualizar_sem_confirmacao_nao_altera(tmp_path, capsys):
    p = write_config(tmp_path)
    original = p.read_text(encoding="utf-8")
    rc = atualizar(p, baixar=lambda: [row(5)], fills_7d=lambda e: 30,
                   input_fn=lambda _: "nao")
    assert rc == 1
    assert p.read_text(encoding="utf-8") == original
    assert not (tmp_path / "config.toml.bak").exists()
    assert "Cancelado" in capsys.readouterr().out


@pytest.mark.parametrize("baixar", [lambda: [], lambda: (_ for _ in ()).throw(OSError("off"))])
def test_atualizar_sem_candidatos_ou_sem_rede_nao_altera(tmp_path, baixar):
    p = write_config(tmp_path)
    original = p.read_text(encoding="utf-8")
    perguntou = []
    rc = atualizar(p, baixar=baixar, fills_7d=lambda e: 30,
                   input_fn=lambda q: perguntou.append(q) or "ATUALIZAR")
    assert rc == 1 and not perguntou
    assert p.read_text(encoding="utf-8") == original

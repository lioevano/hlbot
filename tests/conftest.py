import pytest


@pytest.fixture
def escrever_config(tmp_path):
    """Grava um config.toml em tmp_path e devolve o caminho."""

    def _escrever(lideres=None, extra=""):
        if lideres is None:
            lideres = [("alpha", "0x" + "a" * 40, 30)]
        partes = ["[capital]\nsimulacao_usd = 1000\n"]
        for nome, endereco, fatia in lideres:
            partes.append(
                f'[[lideres]]\nnome = "{nome}"\nendereco = "{endereco}"\nfatia_pct = {fatia}\n'
            )
        partes.append(
            "[risco]\nteto_alavancagem_moeda = 5\nteto_alavancagem_conta = 3\n"
            "stop_diario_pct = 5\nmoedas_permitidas = []\nmoedas_bloqueadas = []\n"
        )
        partes.append(
            "[execucao]\nslippage_max_pct = 1.0\nreconcile_s = 10\n"
            "sim_slippage_pct = 0.05\nsim_taxa_pct = 0.045\n"
        )
        caminho = tmp_path / "config.toml"
        caminho.write_text("\n".join(partes) + extra, encoding="utf-8")
        return caminho

    return _escrever

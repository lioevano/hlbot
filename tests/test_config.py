import pytest
from hyperliquid.utils.constants import MAINNET_API_URL, TESTNET_API_URL

from hlbot.config import ConfigError, load_settings

ENDERECO = "0x" + "a" * 40
CHAVES = {"HL_ACCOUNT_ADDRESS": ENDERECO, "HL_API_SECRET_KEY": "deadbeef"}


def test_padrao_simulacao_sem_chaves(escrever_config):
    s = load_settings(escrever_config(), env={})
    assert s.mode == "simulacao"
    assert s.account_address is None
    assert s.secret_key is None
    assert s.capital_simulacao_usd == 1000
    assert s.lideres[0].nome == "alpha"
    assert s.risco.moeda_permitida("BTC")
    assert s.execucao.reconcile_s == 10


def test_fatias_somando_mais_de_100_falha(escrever_config):
    cfg = escrever_config([("a", ENDERECO, 60), ("b", "0x" + "b" * 40, 50)])
    with pytest.raises(ConfigError):
        load_settings(cfg, env={})


def test_mais_de_10_lideres_falha(escrever_config):
    lideres = [(f"l{i}", "0x" + f"{i:040x}", 5) for i in range(11)]
    with pytest.raises(ConfigError):
        load_settings(escrever_config(lideres), env={})


def test_endereco_invalido_falha(escrever_config):
    with pytest.raises(ConfigError):
        load_settings(escrever_config([("a", "0x123", 30)]), env={})


def test_mode_invalido_falha(escrever_config):
    with pytest.raises(ConfigError):
        load_settings(escrever_config(), env={"MODE": "real"})


def test_hl_network_divergente_falha(escrever_config):
    env = {**CHAVES, "MODE": "testnet", "HL_NETWORK": "mainnet"}
    with pytest.raises(ConfigError):
        load_settings(escrever_config(), env=env)


def test_hl_network_ignora_maiusculas(escrever_config):
    env = {**CHAVES, "MODE": "testnet", "HL_NETWORK": "TestNet"}
    assert load_settings(escrever_config(), env=env).mode == "testnet"


def test_testnet_exige_chaves(escrever_config):
    env = {"MODE": "testnet", "HL_ACCOUNT_ADDRESS": ENDERECO}
    with pytest.raises(ConfigError):
        load_settings(escrever_config(), env=env)


def test_urls_por_modo(escrever_config):
    cfg = escrever_config()
    sim = load_settings(cfg, env={})
    assert sim.exec_url is None
    assert sim.leader_url == MAINNET_API_URL
    tn = load_settings(cfg, env={**CHAVES, "MODE": "testnet"})
    assert tn.exec_url == TESTNET_API_URL
    assert tn.leader_url == MAINNET_API_URL
    mn = load_settings(cfg, env={**CHAVES, "MODE": "mainnet"})
    assert mn.exec_url == MAINNET_API_URL


def test_segredo_nao_aparece_no_repr(escrever_config):
    s = load_settings(escrever_config(), env={**CHAVES, "MODE": "testnet"})
    assert s.secret_key == "deadbeef"
    assert "deadbeef" not in repr(s)


def test_db_por_modo(escrever_config):
    s = load_settings(escrever_config(), env={**CHAVES, "MODE": "testnet"})
    assert s.db_path.name == "hlbot-testnet.db"


def test_config_ausente_falha(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "nao_existe.toml", env={})


# ---------- revisão final ----------


def _trocar(caminho, antigo, novo):
    texto = caminho.read_text(encoding="utf-8")
    assert antigo in texto
    caminho.write_text(texto.replace(antigo, novo), encoding="utf-8")
    return caminho


def test_nome_de_lider_duplicado_falha(escrever_config):
    cfg = escrever_config([("a", ENDERECO, 30), ("a", "0x" + "b" * 40, 30)])
    with pytest.raises(ConfigError):
        load_settings(cfg, env={})


def test_endereco_de_lider_duplicado_falha(escrever_config):
    cfg = escrever_config([("a", "0x" + "a" * 40, 30), ("b", "0x" + "A" * 40, 30)])
    with pytest.raises(ConfigError):
        load_settings(cfg, env={})


@pytest.mark.parametrize("antigo,novo", [
    ("reconcile_s = 10", 'reconcile_s = "dez"'),
    ("reconcile_s = 10", "reconcile_s = true"),
    ("reconcile_s = 10", "reconcile_s = 0.5"),
    ("stop_diario_pct = 5", "stop_diario_pct = 0"),
    ("stop_diario_pct = 5", "stop_diario_pct = 100"),
    ("slippage_max_pct = 1.0", "slippage_max_pct = 0"),
    ("slippage_max_pct = 1.0", "slippage_max_pct = 10.5"),
    ("teto_alavancagem_moeda = 5", "teto_alavancagem_moeda = 0"),
    ("teto_alavancagem_conta = 3", "teto_alavancagem_conta = -1"),
    ("simulacao_usd = 1000", "simulacao_usd = 0"),
    ("sim_slippage_pct = 0.05", "sim_slippage_pct = -0.1"),
    ("sim_slippage_pct = 0.05", "sim_slippage_pct = 11"),
    ("sim_taxa_pct = 0.045", "sim_taxa_pct = -0.01"),
    ("sim_taxa_pct = 0.045", "sim_taxa_pct = 1.5"),
])
def test_valores_fora_da_faixa_falham(escrever_config, antigo, novo):
    cfg = _trocar(escrever_config(), antigo, novo)
    with pytest.raises(ConfigError):
        load_settings(cfg, env={})


@pytest.mark.parametrize("antigo,novo", [
    ("reconcile_s = 10", "reconcile_s = 1"),
    ("slippage_max_pct = 1.0", "slippage_max_pct = 10"),
    ("sim_slippage_pct = 0.05", "sim_slippage_pct = 0"),
    ("sim_taxa_pct = 0.045", "sim_taxa_pct = 1"),
])
def test_limites_validos_aceitos(escrever_config, antigo, novo):
    load_settings(_trocar(escrever_config(), antigo, novo), env={})


def test_arredondar_min_usd(escrever_config):
    assert load_settings(escrever_config(), env={}).execucao.arredondar_min_usd == 0
    cfg = escrever_config(extra="")
    cfg = _trocar(cfg, "sim_taxa_pct = 0.045\n", "sim_taxa_pct = 0.045\narredondar_min_usd = 5\n")
    assert load_settings(cfg, env={}).execucao.arredondar_min_usd == 5
    for ruim in ("10", "-1"):
        cfg = _trocar(escrever_config(), "sim_taxa_pct = 0.045\n",
                      f"sim_taxa_pct = 0.045\narredondar_min_usd = {ruim}\n")
        with pytest.raises(ConfigError):
            load_settings(cfg, env={})


def test_reconcile_s_ausente_usa_padrao(escrever_config):
    cfg = _trocar(escrever_config(), "reconcile_s = 10\n", "")
    assert load_settings(cfg, env={}).execucao.reconcile_s == 10

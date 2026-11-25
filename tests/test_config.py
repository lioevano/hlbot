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

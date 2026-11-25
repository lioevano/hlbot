"""Configuração de logging: terminal (INFO) e arquivo rotativo (DEBUG), sem segredos."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Sequence

FORMATO = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_MARCA = "_hlbot_handler"


class RedactFilter(logging.Filter):
    """Troca qualquer segredo não vazio por ***, na mensagem e no traceback."""

    def __init__(self, secrets: Sequence[str]):
        super().__init__()
        variantes: set[str] = set()
        for s in secrets:
            if not s:
                continue
            variantes.add(s)
            if s.lower().startswith("0x") and len(s) > 2:
                variantes.add(s[2:])
        # mais longos primeiro, para não deixar pedaços
        self._secrets = sorted(variantes, key=len, reverse=True)

    def _limpar(self, texto: str) -> str:
        for s in self._secrets:
            texto = texto.replace(s, "***")
        return texto

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - argumentos de formatação inválidos
            msg = str(record.msg)
        record.msg = self._limpar(msg)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self._limpar(record.exc_text)
        if record.stack_info:
            record.stack_info = self._limpar(record.stack_info)
        return True


def _sem_root_abaixo_de_warning(record: logging.LogRecord) -> bool:
    return record.name != "root" or record.levelno >= logging.WARNING


def setup(log_dir: Path, secrets: Sequence[str]) -> None:
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _MARCA, False):
            root.removeHandler(h)
            h.close()
    # o SDK loga pelo logger raiz (payload assinado, cada mensagem WS): raiz em INFO,
    # DEBUG só para o pacote hlbot
    root.setLevel(logging.INFO)
    logging.getLogger("hlbot").setLevel(logging.DEBUG)

    filtro = RedactFilter(secrets)
    fmt = logging.Formatter(FORMATO)

    terminal = logging.StreamHandler()
    terminal.setLevel(logging.INFO)
    arquivo = RotatingFileHandler(log_dir / "hlbot.log", maxBytes=5_000_000, backupCount=5,
                                  encoding="utf-8")
    arquivo.setLevel(logging.DEBUG)
    arquivo.addFilter(_sem_root_abaixo_de_warning)
    for h in (terminal, arquivo):
        h.setFormatter(fmt)
        h.addFilter(filtro)
        setattr(h, _MARCA, True)
        root.addHandler(h)

    # o SDK registra o payload assinado em DEBUG
    logging.getLogger("hyperliquid").setLevel(logging.WARNING)
    logging.getLogger("websocket").setLevel(logging.WARNING)

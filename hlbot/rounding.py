"""Arredondamento de tamanho e preço conforme as regras da Hyperliquid."""
from decimal import ROUND_DOWN, Decimal


def round_size(sz: float, sz_decimals: int) -> float:
    """Trunca em direção a zero para sz_decimals casas."""
    q = Decimal(1).scaleb(-sz_decimals)
    r = float(Decimal(repr(float(sz))).quantize(q, rounding=ROUND_DOWN))
    return r + 0.0  # normaliza -0.0 para 0.0


def round_price(px: float, sz_decimals: int) -> float:
    """5 algarismos significativos e no máx. 6 - sz_decimals casas (inteiros sempre válidos)."""
    if px >= 1e5:
        return float(round(px))
    return round(float(f"{px:.5g}"), 6 - sz_decimals)

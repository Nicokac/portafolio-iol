"""Reparto del aporte mensual entre los grupos de la cartera segun lo que le falta a cada objetivo."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List

# Grupo de los objetivos -> bloques entre los que se puede elegir para reforzarlo.
TARGET_GROUP_BLOCKS = {
    "liquidez": ("liquidity_ars",),
    "usa": ("defensive", "dividend", "global_index"),
    "argentina": ("fixed_income_ar",),
    "emerging": ("emerging",),
}


def split_by_targets(capital: Decimal, objetivos: List[Dict]) -> Dict[str, Decimal]:
    """Pesos del aporte para cada grupo. `objetivos` son las filas de `build_objetivos`.

    Primero se cubre lo que esta fuera de rango por falta; si alcanza y sobra, el resto se reparte segun
    lo que le falte a los demas. Un grupo que supera su objetivo por mas de la tolerancia no recibe nada.
    """
    urgent: Dict[str, Decimal] = {}
    others: Dict[str, Decimal] = {}
    for row in objetivos:
        if row["key"] not in TARGET_GROUP_BLOCKS or row["estado"] == "sobra":
            continue
        gap = _gap_after_contribution(row, capital)
        if gap > 0:
            (urgent if row["estado"] == "falta" else others)[row["key"]] = gap

    if not urgent:
        return _prorate(capital, others)
    needed = sum(urgent.values())
    if needed >= capital or not others:
        return _prorate(capital, urgent)
    covered = {key: gap.quantize(Decimal("1"), rounding=ROUND_HALF_UP) for key, gap in urgent.items()}
    return {**covered, **_prorate(capital - sum(covered.values()), others)}


def _gap_after_contribution(row: Dict, capital: Decimal) -> Decimal:
    """Lo que le falta al grupo para su objetivo una vez sumado el aporte al patrimonio."""
    missing = Decimal(str(row["monto"]))
    if row["diferencia"] > 0:
        missing = -missing
    return missing + Decimal(str(row["objetivo"])) / 100 * capital


def _prorate(amount: Decimal, weights: Dict[str, Decimal]) -> Dict[str, Decimal]:
    """Reparte `amount` en pesos enteros; el ultimo se lleva el redondeo."""
    total = sum(weights.values())
    shares: Dict[str, Decimal] = {}
    remaining = amount
    for index, (key, weight) in enumerate(weights.items()):
        is_last = index == len(weights) - 1
        share = remaining if is_last else (amount * weight / total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        remaining -= share
        if share > 0:
            shares[key] = share
    return shares


def describe_target(row: Dict) -> str:
    return f"hoy es el {_pct(row['actual'])} de tu patrimonio y tu objetivo es {_pct(row['objetivo'])}"


def _pct(value: float) -> str:
    return f"{float(value):.1f}".removesuffix(".0").replace(".", ",") + "%"

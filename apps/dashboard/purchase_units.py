"""Convierte montos sugeridos en unidades enteras, que es como se compran CEDEARs, acciones y bonos."""
from __future__ import annotations

from typing import Dict, Iterable

# Un fondo se suscribe por monto; los demas instrumentos, por unidad.
FRACTIONAL_TYPES = {"fondocomundeinversion", "caucionespesos"}


def build_unit_prices(portafolio: Iterable) -> Dict[str, float]:
    """Precio en pesos de una unidad. Se usa valorizado / cantidad porque los bonos cotizan cada 100 nominales."""
    prices = {}
    for activo in portafolio:
        if str(activo.tipo or "").strip().lower() in FRACTIONAL_TYPES:
            continue
        quantity = float(activo.cantidad or 0)
        value = float(activo.valorizado or 0)
        if quantity > 0 and value > 0:
            prices[activo.simbolo] = round(value / quantity, 4)
    return prices


def annotate_unit_prices(ranking: Dict, prices: Dict[str, float]) -> Dict:
    """Agrega `unit_price` a cada candidato del ranking que se compra por unidad."""
    def annotate(items):
        return [
            {**item, "unit_price": prices[item["asset"]]} if item.get("asset") in prices else item
            for item in items or []
        ]

    return {
        **ranking,
        "candidate_assets": annotate(ranking.get("candidate_assets")),
        "by_block": [
            {**block, "candidates": annotate(block.get("candidates"))} for block in ranking.get("by_block") or []
        ],
    }


def build_whole_unit_plan(items: list[Dict]) -> list[Dict]:
    """Redondea cada compra hacia abajo y reparte lo que sobra de a una unidad por activo.

    `items` trae `symbol`, `amount` y, si se compra por unidad, `unit_price`.
    Un activo del que no alcanza para una unidad queda afuera.
    """
    plan = []
    leftover = 0.0
    for item in items:
        amount = float(item["amount"])
        price = item.get("unit_price")
        if not price:
            plan.append({"symbol": item["symbol"], "amount": round(amount, 2)})
            continue
        units = int(amount / price + 1e-9)
        leftover += amount - units * price
        plan.append({"symbol": item["symbol"], "units": units, "unit_price": price})

    by_unit = [row for row in plan if "units" in row]
    bought = True
    while bought:
        bought = False
        for row in by_unit:
            if row["unit_price"] <= leftover + 1e-6:
                row["units"] += 1
                leftover -= row["unit_price"]
                bought = True

    result = []
    for row in plan:
        if "units" in row:
            if row["units"] == 0:
                continue
            row = {
                "symbol": row["symbol"],
                "amount": round(row["units"] * row["unit_price"], 2),
                "units": row["units"],
                "unit_price": row["unit_price"],
            }
        result.append(row)
    return result


def plan_total(plan: list[Dict]) -> float:
    return round(sum(float(item.get("amount") or 0) for item in plan), 2)

"""Que tienen adentro los fondos de los que se conoce la ficha. Cambia seguido: actualizar junto con la fecha."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from apps.core.services.analytics_v2.schemas import NormalizedPosition


@dataclass(frozen=True)
class FundPart:
    weight: float
    asset: dict  # Campos de NormalizedPosition que tendria esa parte si se comprara suelta.
    # Parte de la caida de un bono largo que le toca a uno corto.
    fall_share: float = 1.0


@dataclass(frozen=True)
class FundMix:
    as_of: date
    parts: tuple[FundPart, ...]
    # Anual y en pesos, de los 12 rendimientos mensuales de la ficha. None: no hace falta suponerla.
    volatility: float | None = None


_CEDEAR = {"asset_type": "equity", "instrument_type": "CEDEARS", "currency": "ARS"}
_ARGENTINA = {"country": "Argentina", "currency": "ARS"}
_DOLLAR_BOND = {**_ARGENTINA, "asset_type": "bond", "sector": "Soberano"}

FUND_MIXES = {
    # IOL Portafolio Potenciado. Ficha de Adcap Asset Management, redondeada.
    "IOLPORA": FundMix(
        as_of=date(2026, 11, 29),
        volatility=0.11,
        parts=(
            FundPart(0.27, {**_CEDEAR, "country": "USA", "sector": "Tecnología"}),
            FundPart(0.05, {**_CEDEAR, "country": "Latam", "sector": "Finanzas"}),
            FundPart(0.28, {**_ARGENTINA, "asset_type": "equity", "sector": "Finanzas"}),
            FundPart(0.15, _DOLLAR_BOND),
            FundPart(0.15, {**_ARGENTINA, "asset_type": "bond", "sector": "Tasa fija"}),
            FundPart(0.10, {**_ARGENTINA, "asset_type": "cash", "sector": "Liquidez"}),
        ),
    ),
    # IOL Dolar Ahorro Plus: 93% son bonos argentinos en dolares y los mas grandes vencen en 2027.
    "IOLDOLD": FundMix(as_of=date(2026, 11, 29), parts=(FundPart(1.0, _DOLLAR_BOND, fall_share=1 / 3),)),
}


def get_fund_mix(symbol: str | None) -> FundMix | None:
    return FUND_MIXES.get(str(symbol or "").strip().upper())


def split_position(position: NormalizedPosition, mix: FundMix) -> list[tuple[FundPart, NormalizedPosition]]:
    """La posicion del fondo vista como cada una de sus partes."""
    blank = {"strategic_bucket": None, "patrimonial_type": None, "instrument_type": None}
    return [(part, replace(position, **{**blank, **part.asset})) for part in mix.parts]

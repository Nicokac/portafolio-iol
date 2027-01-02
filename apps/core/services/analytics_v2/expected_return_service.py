from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property
from typing import Callable

from django.utils import timezone

from apps.core.config.parametros_benchmark import ParametrosBenchmark
from apps.core.services.analytics_v2.helpers import safe_percentage
from apps.core.services.analytics_v2.scenario_analysis_service import ScenarioAnalysisService
from apps.core.services.analytics_v2.schemas import (
    AnalyticsMetadata,
    ExpectedReturnBucketItem,
    ExpectedReturnResult,
    NormalizedPosition,
    RecommendationSignal,
)
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.fci_classification import is_liquidity_symbol
from apps.core.services.flujos_externos import get_tasa_caucion
from apps.core.services.local_macro_series_service import LocalMacroSeriesService

# Letras (S31G6) y bonos (T30J6) en pesos a tasa fija; bonos CER (TZXM7, TX26).
FIXED_RATE_ARS_SYMBOL = re.compile(r"^[ST]\d{2}[A-Z]\d$")
CER_SYMBOL = re.compile(r"^(TZX|TX)[A-Z]?\d")


@dataclass(frozen=True)
class _Reference:
    """Retorno anual de un grupo: en pesos, o en dolares si `in_usd`. None si falta la inflacion."""

    return_pct: float | None
    basis: str
    assumption: str
    in_usd: bool = False
    warnings: tuple[str, ...] = ()


class ExpectedReturnService:
    """Retorno anual esperado de todo el patrimonio, por grupos de activos (D-032).

    Usa referencias de largo plazo, no lo que paso el ultimo anio. Lo que rinde en dolares se pasa a pesos
    suponiendo que el dolar acompania a la inflacion local, neta de la de Estados Unidos.
    """

    MAX_MACRO_AGE_DAYS = {"uva": 15, "badlar_privada": 15, "ipc_nacional": 80, "riesgo_pais_arg": 15}
    LOW_REAL_EXPECTED_RETURN_THRESHOLD = 0.0
    LOW_NOMINAL_EXPECTED_RETURN_THRESHOLD = 12.0
    HIGH_LIQUIDITY_WEIGHT_THRESHOLD = 30.0
    LIQUIDITY_GAP_THRESHOLD = 5.0

    BUCKET_LABELS = {
        "equity_beta": "Acciones, CEDEARs y cuenta de EE.UU.",
        "fixed_income_ar": "Bonos argentinos en dólares",
        "fixed_income_cer": "Bonos CER",
        "fixed_income_ars": "Letras y bonos a tasa fija en pesos",
        "funds_ars": "Fondos en pesos",
        "funds_usd": "Fondos en dólares",
        "liquidity_ars": "Caución y efectivo en pesos",
        "cash_usd": "Efectivo en dólares",
    }

    def __init__(
        self,
        positions_loader: ScenarioAnalysisService | None = None,
        benchmark_service: BenchmarkSeriesService | None = None,
        macro_service: LocalMacroSeriesService | None = None,
        caucion_rate_loader: Callable[[], float | None] | None = None,
    ):
        self.positions_loader = positions_loader or ScenarioAnalysisService()
        self.benchmark_service = benchmark_service or BenchmarkSeriesService()
        self.macro_service = macro_service or LocalMacroSeriesService()
        self.caucion_rate_loader = caucion_rate_loader or get_tasa_caucion

    def calculate(self) -> dict:
        positions = self.positions_loader._load_patrimonio_positions()  # noqa: SLF001
        if not positions:
            return ExpectedReturnResult(
                expected_return_pct=None,
                real_expected_return_pct=None,
                basis_reference="long_term_references_by_group",
                by_bucket=[],
                metadata=AnalyticsMetadata(
                    methodology="long-term references by asset group, weighted by market value",
                    data_basis="current_patrimony_market_value",
                    limitations="No current positions were found",
                    confidence="low",
                    warnings=["empty_portfolio"],
                ),
            ).to_dict()

        values: dict[str, float] = {}
        for position in positions:
            key = self._resolve_bucket_key(position)
            values[key] = values.get(key, 0.0) + float(position.market_value)
        total = sum(values.values())

        inflation, inflation_basis, warnings = self._inflation
        warnings = list(warnings)
        items: list[ExpectedReturnBucketItem] = []
        weighted_return = covered_value = 0.0
        for key, label in self.BUCKET_LABELS.items():
            value = values.get(key, 0.0)
            if value <= 0:
                continue
            reference = self._references[key]
            return_pct = reference.return_pct
            if return_pct is not None and reference.in_usd:
                return_pct = self._usd_to_ars_return(return_pct, inflation)
            warnings.extend(reference.warnings)
            if return_pct is not None:
                weighted_return += value * return_pct
                covered_value += value
            items.append(
                ExpectedReturnBucketItem(
                    bucket_key=key,
                    label=label,
                    weight_pct=round(safe_percentage(value, total), 2),
                    expected_return_pct=round(return_pct, 2) if return_pct is not None else None,
                    basis_reference=reference.basis,
                    real_expected_return_pct=self._to_real(return_pct, inflation),
                    assumption=reference.assumption,
                )
            )

        expected_return = weighted_return / covered_value if covered_value else None
        if inflation is None:
            warnings.append("missing_inflation_reference")
        warnings = list(dict.fromkeys(warnings))
        return ExpectedReturnResult(
            expected_return_pct=round(expected_return, 2) if expected_return is not None else None,
            real_expected_return_pct=self._to_real(expected_return, inflation),
            basis_reference="long_term_references_by_group",
            by_bucket=items,
            metadata=AnalyticsMetadata(
                methodology=(
                    "the whole patrimony is split into asset groups, each with a long-term reference: US stock market "
                    "history for equities, a base rate plus half the country risk for dollar bonds, inflation for peso funds "
                    "and the user's own recent repo rate for liquidity. USD references are expressed in ARS assuming the "
                    "exchange rate tracks local inflation net of US inflation."
                ),
                data_basis="current_patrimony_market_value",
                limitations=(
                    "This is a structural baseline, not a forecast. All equities share the US stock market reference. "
                    "If the dollar rises less than local inflation, dollar assets return less. "
                    f"Current real return basis: {inflation_basis}."
                ),
                confidence=self._derive_confidence(
                    used_fallback=any(item.startswith("expected_return_fallback") for item in warnings),
                    has_inflation=inflation is not None,
                    has_stale_macro=any(item.startswith("stale_macro_reference") for item in warnings),
                ),
                warnings=warnings,
            ),
        ).to_dict()

    def build_recommendation_signals(self) -> list[dict]:
        result = self.calculate()
        if not result.get("by_bucket"):
            return []

        signals: list[RecommendationSignal] = []
        buckets = {item["bucket_key"]: item for item in result.get("by_bucket", [])}
        expected_return_pct = result.get("expected_return_pct")
        real_expected_return_pct = result.get("real_expected_return_pct")

        liquidity_bucket = buckets.get("liquidity_ars", {})
        liquidity_weight = float(liquidity_bucket.get("weight_pct", 0.0) or 0.0)
        liquidity_expected = liquidity_bucket.get("expected_return_pct")
        equity_bucket = buckets.get("equity_beta", {})
        equity_expected = equity_bucket.get("expected_return_pct")

        if real_expected_return_pct is not None and float(real_expected_return_pct) <= self.LOW_REAL_EXPECTED_RETURN_THRESHOLD:
            signals.append(
                RecommendationSignal(
                    signal_key="expected_return_real_weak",
                    severity="high" if float(real_expected_return_pct) < -2.0 else "medium",
                    title="Retorno real esperado débil",
                    description="La referencia real esperada del portafolio queda en zona baja o negativa frente a inflación.",
                    affected_scope="portfolio",
                    evidence={
                        "real_expected_return_pct": round(float(real_expected_return_pct), 2),
                        "expected_return_pct": round(float(expected_return_pct or 0.0), 2),
                    },
                )
            )
        elif expected_return_pct is not None and float(expected_return_pct) <= self.LOW_NOMINAL_EXPECTED_RETURN_THRESHOLD:
            signals.append(
                RecommendationSignal(
                    signal_key="expected_return_nominal_weak",
                    severity="medium",
                    title="Retorno esperado nominal moderado",
                    description="La referencia nominal del portafolio luce acotada para la composición actual.",
                    affected_scope="portfolio",
                    evidence={
                        "expected_return_pct": round(float(expected_return_pct), 2),
                        "threshold_pct": self.LOW_NOMINAL_EXPECTED_RETURN_THRESHOLD,
                    },
                )
            )

        if (
            liquidity_weight >= self.HIGH_LIQUIDITY_WEIGHT_THRESHOLD
            and liquidity_expected is not None
            and equity_expected is not None
            and (float(equity_expected) - float(liquidity_expected)) >= self.LIQUIDITY_GAP_THRESHOLD
        ):
            signals.append(
                RecommendationSignal(
                    signal_key="expected_return_liquidity_drag",
                    severity="medium",
                    title="Liquidez excedente con retorno esperado menor",
                    description="La liquidez y el cash management pesan demasiado frente a buckets con mejor referencia estructural de retorno.",
                    affected_scope="portfolio",
                    evidence={
                        "liquidity_weight_pct": round(liquidity_weight, 2),
                        "liquidity_expected_return_pct": round(float(liquidity_expected), 2),
                        "equity_expected_return_pct": round(float(equity_expected), 2),
                    },
                )
            )

        return [signal.to_dict() for signal in signals]

    @classmethod
    def _resolve_bucket_key(cls, position: NormalizedPosition) -> str:
        asset_type = (position.asset_type or "").strip().lower()
        in_usd = (position.currency or "").strip().upper() == "USD"
        symbol = position.symbol.strip().upper()

        if asset_type == "cash":
            return "cash_usd" if in_usd else "liquidity_ars"
        if asset_type == "fci" or is_liquidity_symbol(symbol):
            if in_usd:
                return "funds_usd"
            return "liquidity_ars" if is_liquidity_symbol(symbol) else "funds_ars"
        if asset_type == "bond" or (position.patrimonial_type or "").strip().lower() == "bond":
            if (position.sector or "").strip().lower() == "cer" or CER_SYMBOL.match(symbol):
                return "fixed_income_cer"
            return "fixed_income_ars" if FIXED_RATE_ARS_SYMBOL.match(symbol) else "fixed_income_ar"
        return "equity_beta"

    @cached_property
    def _context(self) -> dict:
        return self.macro_service.get_context_summary()

    @cached_property
    def _inflation(self) -> tuple[float | None, str, tuple[str, ...]]:
        for value_key, series_key in (("uva_annualized_pct_30d", "uva"), ("ipc_nacional_variation_yoy", "ipc_nacional")):
            value = self._context.get(value_key)
            if value is not None:
                return float(value), f"macro:{value_key}", self._stale_macro_warnings(series_key)
        return None, "unavailable", ()

    @cached_property
    def _references(self) -> dict[str, _Reference]:
        """Se calculan una sola vez: no dependen de las posiciones."""
        assumptions = ParametrosBenchmark.EXPECTED_RETURN_ASSUMPTIONS
        inflation, inflation_basis, _ = self._inflation
        cer_spread = assumptions["cer_over_inflation"] * 100.0
        funds_usd = assumptions["funds_usd"] * 100.0
        rate = self._build_peso_rate_reference()
        return {
            "equity_beta": self._build_equity_reference(),
            "fixed_income_ar": self._build_dollar_bond_reference(),
            "fixed_income_cer": _Reference(
                ((1 + inflation / 100.0) * (1 + cer_spread / 100.0) - 1) * 100.0 if inflation is not None else None,
                f"{inflation_basis}_plus_spread",
                f"Inflación más {cer_spread:.0f}%",
            ),
            "fixed_income_ars": rate,
            "funds_ars": _Reference(inflation, inflation_basis, "Igual a la inflación"),
            "funds_usd": _Reference(
                funds_usd, "static:funds_usd", f"{funds_usd:.0f}% en dólares, supuesto fijo", in_usd=True
            ),
            "liquidity_ars": rate,
            "cash_usd": _Reference(0.0, "static:cash_usd", "Sin rendimiento en dólares", in_usd=True),
        }

    def _build_equity_reference(self) -> _Reference:
        history = self.benchmark_service.get_long_term_return("cedear_usa")
        if history is None:
            fallback = ParametrosBenchmark.USD_ANNUAL_RETURNS["cedear_usa"] * 100.0
            return _Reference(
                fallback,
                "static:cedear_usa_usd",
                f"{_format_pct(fallback)} en dólares, supuesto fijo",
                in_usd=True,
                warnings=("expected_return_fallback:equity_beta:insufficient_benchmark_history",),
            )
        return _Reference(
            history["annual_return_pct"],
            f"benchmark:cedear_usa:since_{history['since'].year}",
            f"Bolsa de EE.UU. desde {history['since'].year}: {_format_pct(history['annual_return_pct'])} en dólares",
            in_usd=True,
        )

    def _build_dollar_bond_reference(self) -> _Reference:
        """Base en dolares mas la mitad del riesgo pais: la otra mitad compensa la chance de que no paguen."""
        country_risk = self._context.get("riesgo_pais_arg")
        if country_risk is None:
            fallback = ParametrosBenchmark.USD_ANNUAL_RETURNS["bonos_ar"] * 100.0
            return _Reference(
                fallback,
                "static:bonos_ar_usd",
                f"{_format_pct(fallback)} en dólares, supuesto fijo",
                in_usd=True,
                warnings=("expected_return_fallback:fixed_income_ar:missing_country_risk",),
            )
        assumptions = ParametrosBenchmark.EXPECTED_RETURN_ASSUMPTIONS
        base = assumptions["usd_base_rate"] * 100.0
        value = base + float(country_risk) / 100.0 * assumptions["country_risk_share"]
        return _Reference(
            value,
            "macro:riesgo_pais_arg_half",
            f"{base:.0f}% más la mitad del riesgo país: {_format_pct(value)} en dólares",
            in_usd=True,
            warnings=self._stale_macro_warnings("riesgo_pais_arg"),
        )

    def _build_peso_rate_reference(self) -> _Reference:
        own_rate = self.caucion_rate_loader()
        if own_rate is not None:
            return _Reference(own_rate, "own:caucion_recent", "Lo que rindieron tus cauciones en los últimos 3 meses")
        badlar = self._context.get("badlar_privada")
        if badlar is not None:
            return _Reference(
                float(badlar),
                "macro:badlar_privada_latest_annual_rate",
                "Tasa BADLAR",
                warnings=self._stale_macro_warnings("badlar_privada"),
            )
        fallback = ParametrosBenchmark.ANNUAL_RETURNS["caucion_rate"] * 100.0
        return _Reference(
            fallback,
            "static:caucion_rate_fallback",
            f"{_format_pct(fallback)}, supuesto fijo",
            warnings=("expected_return_fallback:liquidity_ars:missing_badlar",),
        )

    @staticmethod
    def _usd_to_ars_return(usd_return_pct: float, inflation_pct: float | None) -> float:
        if inflation_pct is None:
            return usd_return_pct
        devaluation = (1 + float(inflation_pct) / 100.0) / (1 + ParametrosBenchmark.US_ANNUAL_INFLATION)
        return ((1 + usd_return_pct / 100.0) * devaluation - 1) * 100.0

    @staticmethod
    def _to_real(return_pct: float | None, inflation_pct: float | None) -> float | None:
        if return_pct is None or inflation_pct is None:
            return None
        return round(((1 + return_pct / 100.0) / (1 + inflation_pct / 100.0) - 1) * 100.0, 2)

    def _stale_macro_warnings(self, series_key: str) -> tuple[str, ...]:
        latest_date = self._context.get(f"{series_key}_date")
        if latest_date is None or (timezone.localdate() - latest_date).days <= self.MAX_MACRO_AGE_DAYS[series_key]:
            return ()
        return (f"stale_macro_reference:{series_key}:{latest_date.isoformat()}",)

    @staticmethod
    def _derive_confidence(*, used_fallback: bool, has_inflation: bool, has_stale_macro: bool = False) -> str:
        if has_stale_macro:
            return "low"
        if used_fallback and not has_inflation:
            return "low"
        if used_fallback or not has_inflation:
            return "medium"
        return "high"


def _format_pct(value: float) -> str:
    return f"{value:.1f}%".replace(".", ",")

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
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
from apps.core.services.local_macro_series_service import LocalMacroSeriesService


@dataclass(frozen=True)
class _BucketConfig:
    label: str
    benchmark_key: str | None
    static_fallback_pct: float
    currency: str = "USD"
    uses_badlar_macro: bool = False


class ExpectedReturnService:
    """Retorno anual esperado en pesos, por buckets.

    SPY y EMB rinden en dolares: se pasan a pesos suponiendo que el dolar acompania
    a la inflacion local, neta de la de Estados Unidos.
    """

    DAILY_LOOKBACK_PERIODS = 252
    WEEKLY_LOOKBACK_PERIODS = 52
    # Anualizar pocas semanas exagera cualquier movimiento: se pide casi un anio completo.
    MIN_DAILY_OBSERVATIONS = 200
    MIN_WEEKLY_OBSERVATIONS = 40
    MAX_MACRO_AGE_DAYS = {"uva": 15, "badlar_privada": 15, "ipc_nacional": 80}
    LOW_REAL_EXPECTED_RETURN_THRESHOLD = 0.0
    LOW_NOMINAL_EXPECTED_RETURN_THRESHOLD = 12.0
    HIGH_LIQUIDITY_WEIGHT_THRESHOLD = 30.0
    LIQUIDITY_GAP_THRESHOLD = 5.0

    BUCKETS = {
        "equity_beta": _BucketConfig(
            label="Equity beta / CEDEAR",
            benchmark_key="cedear_usa",
            static_fallback_pct=ParametrosBenchmark.USD_ANNUAL_RETURNS["cedear_usa"] * 100.0,
        ),
        "fixed_income_ar": _BucketConfig(
            label="Renta fija AR",
            benchmark_key="bonos_ar",
            static_fallback_pct=ParametrosBenchmark.USD_ANNUAL_RETURNS["bonos_ar"] * 100.0,
        ),
        "liquidity_ars": _BucketConfig(
            label="Liquidez y cash management",
            benchmark_key=None,
            static_fallback_pct=ParametrosBenchmark.ANNUAL_RETURNS["caucion_rate"] * 100.0,
            currency="ARS",
            uses_badlar_macro=True,
        ),
    }

    def __init__(
        self,
        positions_loader: ScenarioAnalysisService | None = None,
        benchmark_service: BenchmarkSeriesService | None = None,
        macro_service: LocalMacroSeriesService | None = None,
    ):
        self.positions_loader = positions_loader or ScenarioAnalysisService()
        self.benchmark_service = benchmark_service or BenchmarkSeriesService()
        self.macro_service = macro_service or LocalMacroSeriesService()

    def calculate(self) -> dict:
        positions = self._load_current_positions()
        if not positions:
            return ExpectedReturnResult(
                expected_return_pct=None,
                real_expected_return_pct=None,
                basis_reference="weighted_bucket_baseline_current_positions",
                by_bucket=[],
                metadata=AnalyticsMetadata(
                    methodology="weighted bucket baseline using institutional benchmark and macro references",
                    data_basis="current_positions_market_value",
                    limitations="No current positions were found",
                    confidence="low",
                    warnings=["empty_portfolio"],
                ),
            ).to_dict()

        grouped_market_value = {bucket_key: 0.0 for bucket_key in self.BUCKETS}
        total_market_value = sum(float(position.market_value) for position in positions)
        for position in positions:
            grouped_market_value[self._resolve_bucket_key(position)] += float(position.market_value)

        context = self.macro_service.get_context_summary()
        inflation_reference = context.get("uva_annualized_pct_30d")
        inflation_reference_basis = "macro:uva_annualized_pct_30d"
        inflation_series = "uva"
        if inflation_reference is None:
            inflation_reference = context.get("ipc_nacional_variation_yoy")
            inflation_reference_basis = "macro:ipc_nacional_variation_yoy"
            inflation_series = "ipc_nacional"

        warnings: list[str] = []
        if inflation_reference is not None:
            warnings.extend(self._stale_macro_warnings(context, inflation_series))
        used_fallback = False
        bucket_items: list[ExpectedReturnBucketItem] = []
        weighted_nominal_return = 0.0
        has_nominal_reference = False

        for bucket_key, config in self.BUCKETS.items():
            market_value = grouped_market_value[bucket_key]
            if market_value <= 0:
                continue

            expected_return_pct, basis_reference, bucket_used_fallback, bucket_warnings = self._resolve_bucket_reference(
                bucket_key,
                config,
                context,
            )
            if config.currency == "USD":
                expected_return_pct = self._usd_to_ars_return(expected_return_pct, inflation_reference)
            weight_pct = round(safe_percentage(market_value, total_market_value), 2)
            bucket_items.append(
                ExpectedReturnBucketItem(
                    bucket_key=bucket_key,
                    label=config.label,
                    weight_pct=weight_pct,
                    expected_return_pct=round(expected_return_pct, 2) if expected_return_pct is not None else None,
                    basis_reference=basis_reference,
                )
            )
            warnings.extend(bucket_warnings)
            used_fallback = used_fallback or bucket_used_fallback
            if expected_return_pct is not None:
                weighted_nominal_return += (weight_pct / 100.0) * expected_return_pct
                has_nominal_reference = True

        expected_return_pct = round(weighted_nominal_return, 2) if has_nominal_reference else None
        real_expected_return_pct = None
        if expected_return_pct is not None and inflation_reference is not None:
            real_expected_return_pct = round(
                (((1 + (expected_return_pct / 100.0)) / (1 + (float(inflation_reference) / 100.0))) - 1) * 100.0,
                2,
            )
        elif expected_return_pct is not None:
            warnings.append("missing_inflation_reference")

        return ExpectedReturnResult(
            expected_return_pct=expected_return_pct,
            real_expected_return_pct=real_expected_return_pct,
            basis_reference="weighted_bucket_baseline_current_positions",
            by_bucket=bucket_items,
            metadata=AnalyticsMetadata(
                methodology=(
                    "current positions are grouped into equity, fixed income and liquidity buckets; "
                    "each bucket uses a simple structural reference based on SPY, EMB or BADLAR, "
                    "with explicit static fallbacks when live references are unavailable. "
                    "USD references are expressed in ARS assuming the exchange rate tracks local inflation net of US inflation. "
                    "Real return uses UVA annualized 30d when available and falls back to IPC yoy."
                ),
                data_basis="current_positions_market_value",
                limitations=(
                    "This is a structural baseline, not a precise forecast. "
                    "Local equities share the global equity proxy in the MVP and real return depends on current inflation reference. "
                    f"Current real return basis: {inflation_reference_basis}."
                ),
                confidence=self._derive_confidence(
                    used_fallback=used_fallback,
                    has_inflation=inflation_reference is not None,
                    has_stale_macro=any(item.startswith("stale_macro_reference") for item in warnings),
                ),
                warnings=list(dict.fromkeys(warnings)),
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

    def _load_current_positions(self) -> list[NormalizedPosition]:
        return self.positions_loader._load_current_positions()

    def _resolve_bucket_key(self, position: NormalizedPosition) -> str:
        asset_type = (position.asset_type or "").strip().lower()
        sector = (position.sector or "").strip().lower()
        strategic_bucket = (position.strategic_bucket or "").strip().lower()
        patrimonial_type = (position.patrimonial_type or "").strip().lower()

        if (
            asset_type in {"cash", "fci"}
            or sector in {"liquidez", "cash mgmt"}
            or strategic_bucket == "liquidez"
            or patrimonial_type in {"cash", "fci"}
        ):
            return "liquidity_ars"
        if asset_type == "bond" or patrimonial_type == "bond":
            return "fixed_income_ar"
        return "equity_beta"

    def _resolve_bucket_reference(
        self,
        bucket_key: str,
        config: _BucketConfig,
        context: dict,
    ) -> tuple[float | None, str, bool, list[str]]:
        if config.uses_badlar_macro:
            badlar = context.get("badlar_privada")
            if badlar is not None:
                return (
                    float(badlar),
                    "macro:badlar_privada_latest_annual_rate",
                    False,
                    self._stale_macro_warnings(context, "badlar_privada"),
                )
            return (
                config.static_fallback_pct,
                "static:caucion_rate_fallback",
                True,
                [f"expected_return_fallback:{bucket_key}:missing_badlar"],
            )

        benchmark_pct, basis_reference = self._build_benchmark_reference(config.benchmark_key)
        if benchmark_pct is not None:
            return benchmark_pct, basis_reference, False, []

        return (
            config.static_fallback_pct,
            f"static:{config.benchmark_key}_usd",
            True,
            [f"expected_return_fallback:{bucket_key}:insufficient_benchmark_history"],
        )

    @staticmethod
    def _usd_to_ars_return(usd_return_pct: float, inflation_pct: float | None) -> float:
        if inflation_pct is None:
            return usd_return_pct
        devaluation = (1 + float(inflation_pct) / 100.0) / (1 + ParametrosBenchmark.US_ANNUAL_INFLATION)
        return ((1 + usd_return_pct / 100.0) * devaluation - 1) * 100.0

    @classmethod
    def _stale_macro_warnings(cls, context: dict, series_key: str) -> list[str]:
        latest_date = context.get(f"{series_key}_date")
        if latest_date is None or (timezone.localdate() - latest_date).days <= cls.MAX_MACRO_AGE_DAYS[series_key]:
            return []
        return [f"stale_macro_reference:{series_key}:{latest_date.isoformat()}"]

    def _build_benchmark_reference(self, benchmark_key: str | None) -> tuple[float | None, str]:
        if not benchmark_key:
            return None, "unavailable"

        daily_dates = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=self.DAILY_LOOKBACK_PERIODS)
        daily_returns = self.benchmark_service.build_daily_returns(benchmark_key, daily_dates).dropna()
        if len(daily_returns) >= self.MIN_DAILY_OBSERVATIONS:
            annualized = self._annualize_returns(daily_returns, periods_per_year=252)
            return annualized, f"benchmark:{benchmark_key}:daily_trailing_{len(daily_returns)}"

        weekly_dates = pd.date_range(end=pd.Timestamp.today().normalize(), periods=self.WEEKLY_LOOKBACK_PERIODS, freq="W-FRI")
        weekly_returns = self.benchmark_service.build_weekly_returns(benchmark_key, weekly_dates).dropna()
        if len(weekly_returns) >= self.MIN_WEEKLY_OBSERVATIONS:
            annualized = self._annualize_returns(weekly_returns, periods_per_year=52)
            return annualized, f"benchmark:{benchmark_key}:weekly_trailing_{len(weekly_returns)}"

        return None, f"benchmark:{benchmark_key}:unavailable"

    @staticmethod
    def _annualize_returns(returns: pd.Series, periods_per_year: int) -> float:
        cumulative_return = (1 + returns.astype(float)).prod()
        if cumulative_return <= 0 or len(returns.index) == 0:
            return 0.0
        annualized = (cumulative_return ** (periods_per_year / len(returns.index))) - 1.0
        return annualized * 100.0

    @staticmethod
    def _derive_confidence(*, used_fallback: bool, has_inflation: bool, has_stale_macro: bool = False) -> str:
        if has_stale_macro:
            return "low"
        if used_fallback and not has_inflation:
            return "low"
        if used_fallback or not has_inflation:
            return "medium"
        return "high"

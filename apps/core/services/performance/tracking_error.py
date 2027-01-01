import math
from typing import Dict

import pandas as pd
from django.db.models import Max

from apps.core.config.parametros_benchmark import ParametrosBenchmark
from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    get_usd_ars_rate,
    normalize_currency,
)
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.core.services.patrimonio_history import build_patrimonio_series, daily_returns
from apps.core.services.risk.volatility_service import VolatilityService
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot


class TrackingErrorService:
    """Calculo de Tracking Error e Information Ratio contra benchmark compuesto."""

    TRADING_DAYS_PER_YEAR = 252
    TRADING_WEEKS_PER_YEAR = 52

    def __init__(
        self,
        benchmark_service: BenchmarkSeriesService | None = None,
        local_macro_service: LocalMacroSeriesService | None = None,
        historical_price_service: IOLHistoricalPriceService | None = None,
    ):
        self.benchmark_service = benchmark_service or BenchmarkSeriesService()
        self.local_macro_service = local_macro_service or LocalMacroSeriesService()
        self.historical_price_service = historical_price_service or IOLHistoricalPriceService()
        self.volatility_service = VolatilityService(
            local_macro_service=self.local_macro_service,
            historical_price_service=self.historical_price_service,
        )

    def calculate(self, days: int = 90) -> Dict[str, float]:
        portfolio_returns, benchmark_returns, frequency_used, fallback_source = self._resolve_return_series(days=days)
        if portfolio_returns.empty or benchmark_returns.empty:
            observations = int(len(portfolio_returns)) if not portfolio_returns.empty else 0
            result = {
                "warning": "insufficient_history",
                "observations": observations,
                "requested_days": days,
                "benchmark_trace": self._build_benchmark_trace(frequency_used),
            }
            if fallback_source:
                result["fallback_source"] = fallback_source
            return result

        active_returns = self._sanitize_returns(portfolio_returns - benchmark_returns)
        if active_returns.empty:
            result = {
                "warning": "insufficient_history",
                "observations": int(len(portfolio_returns)),
                "requested_days": days,
                "benchmark_trace": self._build_benchmark_trace(frequency_used),
            }
            if fallback_source:
                result["fallback_source"] = fallback_source
            return result

        annualization_factor = self.TRADING_DAYS_PER_YEAR if frequency_used == "daily" else self.TRADING_WEEKS_PER_YEAR
        tracking_error = float(active_returns.std()) * (annualization_factor ** 0.5) * 100

        portfolio_total_return = float((1 + portfolio_returns).prod() - 1) * 100
        benchmark_total_return = float((1 + benchmark_returns).prod() - 1) * 100
        excess_return = portfolio_total_return - benchmark_total_return

        information_ratio = None
        if math.isfinite(tracking_error) and tracking_error > 0:
            # Los dos terminos anualizados: retorno activo medio sobre su desvio.
            information_ratio = float(active_returns.mean()) * annualization_factor * 100 / tracking_error
        else:
            tracking_error = None

        result = {
            "portfolio_return_period": round(portfolio_total_return, 2),
            "benchmark_return_period": round(benchmark_total_return, 2),
            "excess_return_period": round(excess_return, 2),
            "observations": int(len(portfolio_returns)),
            "requested_days": days,
            "benchmark_frequency_used": frequency_used,
            "benchmark_trace": self._build_benchmark_trace(frequency_used),
            "benchmark_observations": self._count_historical_observations(
                portfolio_returns.index, frequency=frequency_used, keys=("cedear_usa",)
            ),
        }
        if tracking_error is not None:
            result["tracking_error_annualized"] = round(tracking_error, 2)
        else:
            result["warning"] = "insufficient_history"
        if information_ratio is not None:
            result["information_ratio"] = round(information_ratio, 2)
        if fallback_source:
            result["fallback_source"] = fallback_source
        return result

    def build_comparison_curve(self, days: int = 365, base_value: float = 100.0) -> Dict[str, object]:
        portfolio_returns, benchmark_returns, frequency_used, fallback_source = self._resolve_return_series(days=days)
        if portfolio_returns.empty or benchmark_returns.empty:
            observations = int(len(portfolio_returns)) if not portfolio_returns.empty else 0
            result = {
                "warning": "insufficient_history",
                "requested_days": days,
                "observations": observations,
                "benchmark_trace": self._build_benchmark_trace(frequency_used),
                "series": [],
            }
            if fallback_source:
                result["fallback_source"] = fallback_source
            return result

        portfolio_curve = (1 + portfolio_returns).cumprod() * base_value
        benchmark_curve = (1 + benchmark_returns).cumprod() * base_value

        series = [
            {
                "fecha": idx.date().isoformat(),
                "portfolio": round(float(portfolio_curve.loc[idx]), 2),
                "benchmark": round(float(benchmark_curve.loc[idx]), 2),
            }
            for idx in portfolio_curve.index
            if idx in benchmark_curve.index
        ]
        result = {
            "requested_days": days,
            "observations": len(series),
            "benchmark_frequency_used": frequency_used,
            "benchmark_trace": self._build_benchmark_trace(frequency_used),
            "base_value": base_value,
            "series": series,
        }
        if fallback_source:
            result["fallback_source"] = fallback_source
        return result

    def _get_portfolio_returns_with_metadata(self, days: int) -> tuple[pd.Series, str | None]:
        series = build_patrimonio_series(days)
        if len(series) < 2:
            proxy_returns = self.volatility_service.build_iol_proxy_return_series(days=days)
            if not proxy_returns.empty:
                return proxy_returns, "iol_historical_prices_proxy"
            return pd.Series(dtype=float), None
        return daily_returns(series), None

    def _get_portfolio_returns(self, days: int) -> pd.Series:
        returns, _ = self._get_portfolio_returns_with_metadata(days=days)
        return returns

    def _get_portfolio_weekly_returns(self, days: int) -> pd.Series:
        series = build_patrimonio_series(days)
        if len(series) < 2:
            return pd.Series(dtype=float)
        # Las semanas sin dato quedan NaN: no se compara un salto de varias semanas con una sola.
        weekly = series.resample("W-FRI").last()
        return self._sanitize_returns(weekly.pct_change(fill_method=None))

    def _get_composite_benchmark_returns(self, index, frequency: str = "daily") -> pd.Series:
        weights = self._infer_weights_from_portfolio()
        annual_returns = ParametrosBenchmark.ANNUAL_RETURNS
        mappings = ParametrosBenchmark.BENCHMARK_MAPPINGS
        benchmark_returns = pd.Series(0.0, index=index, dtype=float)
        period_factor = self.TRADING_DAYS_PER_YEAR if frequency == "daily" else self.TRADING_WEEKS_PER_YEAR
        fx_returns = self.local_macro_service.build_fx_returns(index) if frequency == "daily" else pd.Series(dtype=float)

        for key, weight in weights.items():
            if weight <= 0:
                continue

            if frequency == "daily":
                historical_returns = self.benchmark_service.build_daily_returns(key, index)
            else:
                historical_returns = self.benchmark_service.build_weekly_returns(key, index)

            if key == "liquidez":
                periods_per_year = self.TRADING_DAYS_PER_YEAR if frequency == "daily" else self.TRADING_WEEKS_PER_YEAR
                local_rate_returns = self.local_macro_service.build_rate_returns(
                    "badlar_privada",
                    index,
                    periods_per_year=periods_per_year,
                )
                if not local_rate_returns.empty:
                    historical_returns = local_rate_returns
            elif not historical_returns.empty and not fx_returns.empty:
                # SPY y EMB cotizan en dolares y la cartera se mide en pesos.
                historical_returns = (1 + historical_returns) * (1 + fx_returns.reindex(index).fillna(0.0)) - 1

            fallback_period_return = annual_returns[mappings[key]] / period_factor
            if historical_returns.empty:
                benchmark_returns = benchmark_returns.add(
                    weight * fallback_period_return,
                    fill_value=0.0,
                )
            else:
                benchmark_returns = benchmark_returns.add(
                    historical_returns.fillna(fallback_period_return) * weight,
                    fill_value=0.0,
                )

        return benchmark_returns.astype(float)

    def _resolve_return_series(self, days: int):
        daily_portfolio_returns, daily_fallback_source = self._get_portfolio_returns_with_metadata(days=days)
        weekly_portfolio_returns = self._get_portfolio_weekly_returns(days=days)

        daily_historical_observations = self._count_historical_observations(
            daily_portfolio_returns.index,
            frequency="daily",
        ) if not daily_portfolio_returns.empty else 0
        weekly_historical_observations = self._count_historical_observations(
            weekly_portfolio_returns.index,
            frequency="weekly",
        ) if not weekly_portfolio_returns.empty else 0

        if daily_historical_observations >= max(2, weekly_historical_observations):
            daily_benchmark_returns = self._get_composite_benchmark_returns(
                daily_portfolio_returns.index,
                frequency="daily",
            )
            return daily_portfolio_returns, daily_benchmark_returns, "daily", daily_fallback_source
        if weekly_historical_observations >= 2:
            weekly_benchmark_returns = self._get_composite_benchmark_returns(
                weekly_portfolio_returns.index,
                frequency="weekly",
            )
            return weekly_portfolio_returns, weekly_benchmark_returns, "weekly", None
        daily_benchmark_returns = self._get_composite_benchmark_returns(
            daily_portfolio_returns.index,
            frequency="daily",
        ) if not daily_portfolio_returns.empty else pd.Series(dtype=float)
        return daily_portfolio_returns, daily_benchmark_returns, "daily", daily_fallback_source

    @staticmethod
    def _sanitize_returns(returns: pd.Series) -> pd.Series:
        if returns is None:
            return pd.Series(dtype=float)
        return (
            pd.to_numeric(returns, errors="coerce")
            .replace([float("inf"), float("-inf")], pd.NA)
            .dropna()
        )

    def _count_historical_observations(self, index, frequency: str, keys: tuple | None = None) -> int:
        weights = self._infer_weights_from_portfolio()
        observations = 0

        for key, weight in weights.items():
            if weight <= 0 or (keys and key not in keys):
                continue
            if frequency == "daily":
                series = self.benchmark_service.build_daily_returns(key, index)
            else:
                series = self.benchmark_service.build_weekly_returns(key, index)
            if key == "liquidez":
                periods_per_year = self.TRADING_DAYS_PER_YEAR if frequency == "daily" else self.TRADING_WEEKS_PER_YEAR
                local_rate_returns = self.local_macro_service.build_rate_returns(
                    "badlar_privada",
                    index,
                    periods_per_year=periods_per_year,
                )
                if not local_rate_returns.empty:
                    series = local_rate_returns
            observations = max(observations, int(len(series.dropna())))

        return observations

    def _infer_weights_from_portfolio(self):
        latest_port = ActivoPortafolioSnapshot.objects.aggregate(
            latest=Max("fecha_extraccion")
        )["latest"]
        latest_resumen = ResumenCuentaSnapshot.objects.aggregate(
            latest=Max("fecha_extraccion")
        )["latest"]

        if not latest_port:
            return ParametrosBenchmark.DEFAULT_WEIGHTS.copy()

        cuentas = (
            list(ResumenCuentaSnapshot.objects.filter(fecha_extraccion=latest_resumen)) if latest_resumen else []
        )
        usd_ars_rate = get_usd_ars_rate(cuentas)
        activos = convert_usd_positions_to_ars(
            list(ActivoPortafolioSnapshot.objects.filter(fecha_extraccion=latest_port)), usd_ars_rate
        )
        if not activos:
            return ParametrosBenchmark.DEFAULT_WEIGHTS.copy()

        symbols = [a.simbolo for a in activos]
        params = {
            p.simbolo: p for p in ParametroActivo.objects.filter(simbolo__in=symbols)
        }

        total_assets = sum(float(a.valorizado) for a in activos)
        cash = sum(
            float(c.disponible) * (float(usd_ars_rate or 1) if normalize_currency(c.moneda) == "USD" else 1.0)
            for c in cuentas
        )

        total = total_assets + cash
        if total <= 0:
            return ParametrosBenchmark.DEFAULT_WEIGHTS.copy()

        cedear_usa = 0.0
        bonos_ar = 0.0
        liquidity = cash
        for activo in activos:
            value = float(activo.valorizado)
            param = params.get(activo.simbolo)
            country = (param.pais_exposicion if param else "").lower()
            patrimonial = (param.tipo_patrimonial if param else "").lower()
            asset_type = (activo.tipo or "").upper()

            if country in {"usa", "estados unidos"} and asset_type == "CEDEARS":
                cedear_usa += value
            # Los fondos comunes y la caucion rinden en pesos: se comparan con la tasa, no con SPY.
            if asset_type in {"FONDOCOMUNDEINVERSION", "CAUCIONESPESOS"}:
                liquidity += value
            elif country == "argentina" and ("bond" in patrimonial or asset_type == "TITULOSPUBLICOS"):
                bonos_ar += value

        weights = {
            "cedear_usa": cedear_usa / total,
            "bonos_ar": bonos_ar / total,
            "liquidez": liquidity / total,
        }

        residual = 1 - sum(weights.values())
        if residual > 0:
            weights["cedear_usa"] += residual
        return weights

    def _build_benchmark_trace(self, frequency: str) -> list[dict]:
        weights = self._infer_weights_from_portfolio()
        trace = []
        for key, weight in weights.items():
            mapping_key = ParametrosBenchmark.BENCHMARK_MAPPINGS.get(key)
            historical_cfg = ParametrosBenchmark.HISTORICAL_SERIES.get(key, {})
            uses_local_rate = key == "liquidez"
            source = "local_macro" if uses_local_rate else historical_cfg.get("provider", "synthetic")
            reference = "badlar_privada" if uses_local_rate else historical_cfg.get("symbol", mapping_key)
            interval = "daily" if frequency == "daily" else "weekly_adjusted"
            trace.append(
                {
                    "bucket": key,
                    "weight": round(weight * 100, 2),
                    "source": source,
                    "reference": reference,
                    "fallback_reference": mapping_key,
                    "frequency_used": frequency,
                    "historical_interval": interval,
                }
            )
        return trace

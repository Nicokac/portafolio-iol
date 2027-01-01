from datetime import timedelta
from typing import Dict

import pandas as pd
from django.db.models import Max
from django.utils import timezone

from apps.core.services.account_valuation import convert_latest_positions_to_ars
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.core.services.patrimonio_history import build_patrimonio_series, daily_returns
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


class VolatilityService:
    """Volatilidad historica sobre variaciones diarias del patrimonio, sin los aportes y retiros importados."""

    TRADING_DAYS_PER_YEAR = 252
    # Variaciones diarias necesarias: cerca de un mes de ruedas. Con menos, el resultado es ruido.
    MIN_OBSERVATIONS = 20
    MAX_ABS_DAILY_RETURN = 0.50

    def __init__(
        self,
        local_macro_service: LocalMacroSeriesService | None = None,
        historical_price_service: IOLHistoricalPriceService | None = None,
    ):
        self.local_macro_service = local_macro_service or LocalMacroSeriesService()
        self.historical_price_service = historical_price_service or IOLHistoricalPriceService()
        self._proxy_cache: Dict[int, tuple] = {}

    def calculate_volatility(self, days: int = 30, *, permitir_proxy: bool = True) -> Dict[str, float]:
        """Con `permitir_proxy=False` nunca reemplaza el historial propio por la cartera actual con precios viejos."""
        series = build_patrimonio_series(days)
        returns = daily_returns(series)
        observations = len(returns)
        if observations < self.MIN_OBSERVATIONS:
            if permitir_proxy:
                iol_result = self._fallback_volatility_from_iol_historical_prices(days=days, observations=observations)
                if not iol_result.get("warning"):
                    return iol_result
            return {
                "warning": "insufficient_history",
                "required_min_observations": self.MIN_OBSERVATIONS,
                "observations": observations,
            }

        return self._build_volatility_result_from_returns(
            returns=returns,
            observations=observations,
            history_span_days=int((series.index[-1] - series.index[0]).days),
        )

    def _fallback_volatility_from_iol_historical_prices(self, days: int, observations: int) -> Dict[str, float]:
        proxy_returns, proxy_metadata = self.build_iol_proxy_return_series_with_metadata(days=days)
        proxy_observations = int(len(proxy_returns.index) + 1) if not proxy_returns.empty else 0
        history_span_days = (
            int((proxy_returns.index.max() - proxy_returns.index.min()).days)
            if len(proxy_returns.index) >= 2
            else 0
        )
        result = self._build_volatility_result_from_returns(
            returns=proxy_returns,
            observations=proxy_observations,
            history_span_days=history_span_days,
        )
        if result.get("warning"):
            result["observations"] = int(observations)
            return result

        result["fallback_source"] = "iol_historical_prices_proxy"
        result["returns_basis"] = "current_weights_proxy"
        result["proxy_observations"] = proxy_observations
        result.update(proxy_metadata)
        return result

    def build_iol_proxy_return_series(self, days: int) -> pd.Series:
        proxy_returns, _ = self.build_iol_proxy_return_series_with_metadata(days=days)
        return proxy_returns

    def build_iol_proxy_return_series_with_metadata(self, days: int) -> tuple[pd.Series, Dict[str, float | int]]:
        """Recorre los precios de toda la cartera: VaR y CVaR la piden varias veces por calculo."""
        if days not in self._proxy_cache:
            self._proxy_cache[days] = self._compute_iol_proxy_return_series(days)
        returns, metadata = self._proxy_cache[days]
        return returns.copy(), dict(metadata)

    def _compute_iol_proxy_return_series(self, days: int) -> tuple[pd.Series, Dict[str, float | int]]:
        latest_extraction = ActivoPortafolioSnapshot.objects.aggregate(latest=Max("fecha_extraccion"))["latest"]
        if not latest_extraction:
            return pd.Series(dtype=float), self._build_proxy_metadata()

        positions = convert_latest_positions_to_ars(
            list(
                ActivoPortafolioSnapshot.objects.filter(fecha_extraccion=latest_extraction)
                .exclude(simbolo__isnull=True)
                .exclude(simbolo="")
                .exclude(mercado__isnull=True)
                .exclude(mercado="")
            )
        )
        if not positions:
            return pd.Series(dtype=float), self._build_proxy_metadata()

        total_value = sum(float(position.valorizado or 0.0) for position in positions)
        if total_value <= 0:
            return pd.Series(dtype=float), self._build_proxy_metadata(total_positions=len(positions))

        end_date = timezone.now().date()
        start_date = end_date - timedelta(days=days)
        business_dates = pd.bdate_range(start=start_date, end=end_date)
        if len(business_dates) < 2:
            return pd.Series(dtype=float), self._build_proxy_metadata(
                total_positions=len(positions),
                total_value=total_value,
            )

        weighted_returns = []
        covered_value = 0.0
        covered_positions = 0
        for position in positions:
            symbol = position.simbolo
            market = position.mercado
            series = self.historical_price_service.build_close_series(symbol, market, business_dates)
            if series.empty or len(series.dropna()) < 2:
                continue

            asset_returns = self._sanitize_returns(pd.to_numeric(series, errors="coerce").pct_change())
            if asset_returns.empty:
                continue

            position_value = float(position.valorizado or 0.0)
            weight = position_value / total_value
            weighted_returns.append(asset_returns.mul(weight))
            covered_value += position_value
            covered_positions += 1

        proxy_metadata = self._build_proxy_metadata(
            total_positions=len(positions),
            covered_positions=covered_positions,
            total_value=total_value,
            covered_value=covered_value,
        )

        if not weighted_returns:
            return pd.Series(dtype=float), proxy_metadata

        proxy_returns = pd.concat(weighted_returns, axis=1).fillna(0.0).sum(axis=1)
        return self._sanitize_returns(pd.to_numeric(proxy_returns, errors="coerce")).sort_index(), proxy_metadata

    @staticmethod
    def _build_proxy_metadata(
        total_positions: int = 0,
        covered_positions: int = 0,
        total_value: float = 0.0,
        covered_value: float = 0.0,
    ) -> Dict[str, float | int]:
        coverage_pct = (covered_value / total_value * 100) if total_value > 0 else 0.0
        return {
            "proxy_total_positions": int(total_positions),
            "proxy_covered_positions": int(covered_positions),
            "proxy_coverage_pct": round(coverage_pct, 2),
        }

    def _build_volatility_result(self, df: pd.DataFrame) -> Dict[str, float]:
        returns = self._sanitize_returns(df["total_iol"].pct_change())
        history_span_days = int((df.index.max() - df.index.min()).days) if len(df.index) >= 2 else 0
        return self._build_volatility_result_from_returns(
            returns=returns,
            observations=int(len(df.index)),
            history_span_days=history_span_days,
        )

    def _build_volatility_result_from_returns(
        self,
        returns: pd.Series,
        observations: int,
        history_span_days: int,
    ) -> Dict[str, float]:
        if returns is None:
            returns = pd.Series(dtype=float)

        returns = self._sanitize_returns(returns)
        raw_observations = int(len(returns))
        returns = returns[returns.abs() <= self.MAX_ABS_DAILY_RETURN]
        if returns.empty or len(returns) < 2 or observations < self.MIN_OBSERVATIONS:
            return {
                "warning": "insufficient_history",
                "required_min_observations": self.MIN_OBSERVATIONS,
                "observations": int(observations),
            }

        daily_vol = float(returns.std())
        annualized_vol = daily_vol * (self.TRADING_DAYS_PER_YEAR ** 0.5)

        result = {
            "daily_volatility": round(daily_vol * 100, 2),
            "annualized_volatility": round(annualized_vol * 100, 2),
            "sample_size": int(len(returns)),
            "outlier_returns_filtered": raw_observations - int(len(returns)),
            "history_span_days": history_span_days,
            "observations": int(observations),
            "returns_basis": "total_patrimony",
        }

        mean_return = float(returns.mean())
        if daily_vol > 0:
            sharpe = mean_return / daily_vol * (self.TRADING_DAYS_PER_YEAR ** 0.5)
            result["sharpe_ratio"] = round(sharpe, 2)

            try:
                badlar_returns = self.local_macro_service.build_rate_returns(
                    "badlar_privada",
                    returns.index,
                    periods_per_year=self.TRADING_DAYS_PER_YEAR,
                )
            except Exception:
                badlar_returns = pd.Series(dtype=float)
            if not badlar_returns.empty:
                excess_returns = returns.sub(badlar_returns.fillna(0.0), fill_value=0.0)
                sharpe_badlar = float(excess_returns.mean()) / daily_vol * (self.TRADING_DAYS_PER_YEAR ** 0.5)
                result["sharpe_ratio_badlar"] = round(sharpe_badlar, 2)

        downside = returns[returns < 0]
        if not downside.empty:
            downside_vol = float(downside.std())
            if downside_vol > 0:
                sortino = mean_return / downside_vol * (self.TRADING_DAYS_PER_YEAR ** 0.5)
                result["sortino_ratio"] = round(sortino, 2)

        return result

    @staticmethod
    def _sanitize_returns(returns: pd.Series) -> pd.Series:
        if returns is None:
            return pd.Series(dtype=float)
        return (
            pd.to_numeric(returns, errors="coerce")
            .replace([float("inf"), float("-inf")], pd.NA)
            .dropna()
        )

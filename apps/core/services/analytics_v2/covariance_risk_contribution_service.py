from __future__ import annotations

from copy import deepcopy

import numpy as np
import pandas as pd

from apps.core.services.analytics_v2.risk_contribution_service import RiskContributionService
from apps.core.services.analytics_v2.schemas import AnalyticsMetadata, RiskContributionItem, RiskContributionResult
from apps.core.services.observability import record_state
from apps.core.services.retornos_activos import DIAS_HISTORIAL


class CovarianceAwareRiskContributionService:
    """Risk contribution avanzado usando covarianza cuando la historia lo permite."""

    MIN_ELIGIBLE_ASSETS = 3
    # Peso minimo con volatilidad medida; el resto entra con una estimada.
    MIN_COVERAGE_PCT = 70.0
    MIN_COMMON_OBSERVATIONS = 30

    def __init__(self, base_service: RiskContributionService | None = None):
        self.base_service = base_service or RiskContributionService()

    def calculate(self, lookback_days: int = DIAS_HISTORIAL, top_n: int = 5) -> dict:
        positions = self.base_service._load_current_invested_positions()  # noqa: SLF001
        if not positions:
            return self._fallback_result(
                reason="empty_portfolio",
                lookback_days=lookback_days,
                top_n=top_n,
            )

        total_invested = sum(float(position.valorizado) for position in positions)
        symbols = [position.simbolo for position in positions]
        params = self.base_service._load_parameters(positions)  # noqa: SLF001

        returns = self.base_service._load_returns(symbols, lookback_days=lookback_days)  # noqa: SLF001
        measured = [position for position in positions if position.simbolo in returns]
        estimated_symbols = [position.simbolo for position in positions if position.simbolo not in returns]
        measured_total = sum(float(position.valorizado) for position in measured)
        coverage_pct = (measured_total / total_invested * 100.0) if total_invested > 0 else 0.0
        observations = int(returns.notna().sum().min()) if measured else 0
        fallback_context = {
            "lookback_days": lookback_days,
            "top_n": top_n,
            "observations": observations,
            "coverage_pct": coverage_pct,
            "covered_symbols": [position.simbolo for position in measured],
            "excluded_symbols": estimated_symbols,
        }
        if len(measured) < self.MIN_ELIGIBLE_ASSETS:
            return self._fallback_result(reason="insufficient_covariance_history", **fallback_context)
        if coverage_pct < self.MIN_COVERAGE_PCT:
            return self._fallback_result(reason="insufficient_covariance_coverage", **fallback_context)

        volatilities = [
            self.base_service._resolve_volatility_proxy(  # noqa: SLF001
                position, params.get(position.simbolo), returns
            )
            for position in positions
        ]
        volatility_values = np.array([volatility.value for volatility in volatilities])
        covariance_matrix = self._build_correlation(returns, symbols) * np.outer(volatility_values, volatility_values)
        weights = np.array([float(position.valorizado) for position in positions]) / total_invested

        portfolio_variance = float(weights @ covariance_matrix @ weights)
        if not np.isfinite(portfolio_variance) or portfolio_variance <= 0:
            return self._fallback_result(reason="non_positive_portfolio_volatility", **fallback_context)

        portfolio_volatility = float(np.sqrt(portfolio_variance))
        marginal_risk = covariance_matrix @ weights / portfolio_volatility
        total_risk = weights * marginal_risk
        total_risk_sum = float(total_risk.sum())

        items = []
        for idx, position in enumerate(positions):
            param = params.get(position.simbolo)
            items.append(
                RiskContributionItem(
                    symbol=position.simbolo,
                    weight_pct=round(float(weights[idx]) * 100.0, 2),
                    volatility_proxy=round(volatilities[idx].value * 100.0, 2),
                    risk_score=round(float(total_risk[idx]), 6),
                    contribution_pct=round(float(total_risk[idx] / total_risk_sum * 100.0), 2),
                    sector=param.sector if param else "unknown",
                    country=param.pais_exposicion if param else "unknown",
                    asset_type=self.base_service._resolve_asset_type(position, param),  # noqa: SLF001
                    used_volatility_fallback=volatilities[idx].used_fallback,
                )
            )

        result = RiskContributionResult(
            items=items,
            by_sector=self.base_service._aggregate_items(items, "sector"),  # noqa: SLF001
            by_country=self.base_service._aggregate_items(items, "country", normalizer=self.base_service._aggregate_items.__globals__["normalize_country_label"]),  # noqa: SLF001
            by_asset_type=self.base_service._aggregate_items(items, "asset_type"),  # noqa: SLF001
            top_contributors=self.base_service._aggregate_items.__globals__["rank_top_items"](items, lambda item: item.contribution_pct, limit=top_n),  # noqa: SLF001
            metadata=AnalyticsMetadata(
                methodology=(
                    "portfolio_vol = sqrt(w'Sw); marginal_risk = (Sw)/portfolio_vol; "
                    "total_risk = w * marginal_risk; contribution_pct = total_risk / sum(total_risk)"
                ),
                data_basis="invested_portfolio_market_value",
                limitations=(
                    "Assets without enough prices keep a fixed volatility by type and the average correlation. "
                    "Falls back to MVP proxy model when invested coverage is insufficient."
                ),
                confidence="medium" if estimated_symbols else "high",
                warnings=[volatility.warning for volatility in volatilities if volatility.warning],
            ),
        ).to_dict()
        result.update(
            {
                "model_variant": "covariance_aware",
                "covariance_observations": observations,
                "portfolio_volatility_proxy": round(portfolio_volatility * 100.0, 2),
                "undiversified_volatility": round(float(weights @ volatility_values) * 100.0, 2),
                "coverage_pct": round(coverage_pct, 2),
                "covered_symbols": fallback_context["covered_symbols"],
                "excluded_symbols": estimated_symbols,
            }
        )
        self._record_model_variant(
            model_variant="covariance_aware",
            observations=observations,
            coverage_pct=coverage_pct,
        )
        return result

    @classmethod
    def _build_correlation(cls, returns: pd.DataFrame, symbols: list[str]) -> np.ndarray:
        """Correlacion por pares. Donde faltan datos se usa el promedio: cero haria parecer la cartera mas segura."""
        measured = returns.corr(min_periods=cls.MIN_COMMON_OBSERVATIONS)
        pairs = measured.to_numpy()[np.triu_indices(len(measured), k=1)]
        average = float(np.nanmean(pairs)) if np.isfinite(pairs).any() else 0.0
        matrix = measured.reindex(index=symbols, columns=symbols).fillna(average).to_numpy(copy=True)
        np.fill_diagonal(matrix, 1.0)
        # Armada por pares puede no ser una correlacion valida: se anulan los autovalores negativos.
        values, vectors = np.linalg.eigh(matrix)
        matrix = (vectors * np.clip(values, 0.0, None)) @ vectors.T
        scale = np.sqrt(np.diag(matrix))
        return matrix / np.outer(scale, scale)

    def build_recommendation_signals(self, lookback_days: int = DIAS_HISTORIAL, top_n: int = 5) -> list[dict]:
        result = self.calculate(lookback_days=lookback_days, top_n=top_n)
        return self.base_service._build_recommendation_signals_from_result(result)  # noqa: SLF001

    def _fallback_result(
        self,
        *,
        reason: str,
        lookback_days: int,
        top_n: int,
        observations: int = 0,
        coverage_pct: float = 0.0,
        covered_symbols: list[str] | None = None,
        excluded_symbols: list[str] | None = None,
    ) -> dict:
        result = deepcopy(self.base_service.calculate(lookback_days=lookback_days, top_n=top_n))
        metadata = result.setdefault("metadata", {})
        warnings = list(metadata.get("warnings", []))
        if reason not in warnings:
            warnings.append(reason)
        metadata["warnings"] = warnings
        if metadata.get("confidence") == "high":
            metadata["confidence"] = "medium"
        result.update(
            {
                "model_variant": "mvp_proxy",
                "covariance_observations": int(observations),
                "portfolio_volatility_proxy": None,
                "undiversified_volatility": None,
                "coverage_pct": round(coverage_pct, 2),
                "covered_symbols": covered_symbols or [],
                "excluded_symbols": excluded_symbols or [],
            }
        )
        self._record_model_variant(
            model_variant="mvp_proxy",
            observations=observations,
            coverage_pct=coverage_pct,
            reason=reason,
        )
        return result

    @staticmethod
    def _record_model_variant(
        *,
        model_variant: str,
        observations: int,
        coverage_pct: float,
        reason: str | None = None,
    ) -> None:
        record_state(
            "analytics_v2.risk_contribution.model_variant",
            model_variant,
            extra={
                "observations": int(observations),
                "coverage_pct": round(float(coverage_pct), 2),
                "reason": reason,
            },
        )

from __future__ import annotations

import unicodedata
from decimal import Decimal
from typing import Callable

from apps.core.services.analytics_v2 import (
    CovarianceAwareRiskContributionService,
    FactorExposureService,
    RiskContributionService,
    ScenarioAnalysisService,
    StressFragilityService,
)
from apps.core.services.analytics_v2.schemas import NormalizedPosition
from apps.core.services.fci_classification import is_liquidity_symbol
from apps.core.services.monthly_allocation_service import MonthlyAllocationService


class CandidateAssetRankingService:
    """Rankea activos ya presentes en cartera para reforzar bloques recomendados del aporte mensual."""

    MAX_CANDIDATES_PER_BLOCK = 5
    # Puntos que suma o resta un activo por lo que caeria en la peor crisis de la cartera.
    MAX_CRISIS_POINTS = 2.0
    # Un activo cae entre la mitad y una vez y media de lo que cae su tipo, segun su volatilidad.
    VOLATILITY_FACTOR_RANGE = (0.5, 1.5)
    EMERGING_COUNTRIES = {"latam", "brasil", "china", "emergentes", "em"}

    def __init__(
        self,
        *,
        monthly_allocation_loader: Callable[[Decimal | int | float | str], dict] | None = None,
        positions_loader: Callable[[], list[NormalizedPosition]] | None = None,
        factor_exposure_service: FactorExposureService | None = None,
        stress_fragility_service: StressFragilityService | None = None,
        scenario_analysis_service: ScenarioAnalysisService | None = None,
        risk_contribution_service: RiskContributionService | None = None,
        covariance_risk_contribution_service: CovarianceAwareRiskContributionService | None = None,
        impact_scorer: Callable[[str, float], float | None] | None = None,
    ):
        self.impact_scorer = impact_scorer
        self.monthly_allocation_loader = monthly_allocation_loader or MonthlyAllocationService().build_plan
        self.factor_exposure_service = factor_exposure_service or FactorExposureService()
        self.stress_fragility_service = stress_fragility_service or StressFragilityService()
        self.scenario_analysis_service = scenario_analysis_service or ScenarioAnalysisService()
        self.risk_contribution_service = risk_contribution_service or RiskContributionService()
        self.covariance_risk_contribution_service = (
            covariance_risk_contribution_service or CovarianceAwareRiskContributionService()
        )
        self.positions_loader = positions_loader or self.scenario_analysis_service._load_current_positions  # noqa: SLF001

    def build_ranking(self, capital_amount: Decimal | int | float | str) -> dict:
        monthly_plan = self.monthly_allocation_loader(capital_amount)
        positions = self.positions_loader() or []
        if not positions:
            return self._empty_result(monthly_plan, "No hay activos elegibles en cartera para rankear candidatos.")

        recommended_blocks = monthly_plan.get("recommended_blocks", [])
        if not recommended_blocks:
            return self._empty_result(monthly_plan, "No hay bloques recomendados para derivar candidatos de compra.")

        analytics = self._load_analytics()
        crisis_points = self._build_crisis_points(analytics)
        flat_candidates = []
        by_block = []
        # El mismo monto para todos: asi el efecto de cada activo es comparable entre si.
        trial_amount = float(monthly_plan.get("capital_total") or 0) / len(recommended_blocks)
        impact_by_symbol: dict[str, float | None] = {}

        for block_index, block in enumerate(recommended_blocks, start=1):
            bucket = str(block.get("bucket") or "").strip()
            block_candidates = []
            for position in positions:
                if not self._position_matches_block(position, bucket):
                    continue
                score, reasons = self._score_candidate(position, bucket, monthly_plan, analytics)
                points = crisis_points.get(position.symbol, 0.0)
                score += points
                if points:
                    reasons.append("worst_crisis_helps" if points > 0 else "worst_crisis_hurts")
                if score <= 0:
                    continue
                block_candidates.append(
                    {
                        "asset": position.symbol,
                        "block": bucket,
                        "block_label": block.get("label", bucket),
                        "score": round(score, 2),
                        "crisis_points": round(points, 2),
                        "reasons": reasons,
                        "main_reason": (reasons[1:] or reasons or ["block_match"])[0],
                        "market_value": position.market_value,
                        "impact_score": self._get_impact(position.symbol, trial_amount, impact_by_symbol),
                    }
                )

            sorted_candidates = sorted(
                block_candidates,
                key=lambda item: (
                    -float(item["score"]),
                    -(item["impact_score"] if item["impact_score"] is not None else 0.0),
                    item["market_value"],
                    item["asset"],
                ),
            )[: self.MAX_CANDIDATES_PER_BLOCK]

            ranked_candidates = [
                {
                    **item,
                    "rank": index,
                    "block_rank": block_index,
                }
                for index, item in enumerate(sorted_candidates, start=1)
            ]
            by_block.append(
                {
                    "block": bucket,
                    "label": block.get("label", bucket),
                    "score": block.get("score"),
                    "candidates": ranked_candidates,
                }
            )
            flat_candidates.extend(ranked_candidates)

        explanation = self._build_explanation(flat_candidates, analytics.get("worst_crisis"))
        return {
            "capital_total": monthly_plan.get("capital_total", 0),
            "worst_crisis_label": (analytics.get("worst_crisis") or {}).get("label"),
            "candidate_assets_count": len(flat_candidates),
            "candidate_assets": flat_candidates,
            "by_block": by_block,
            "explanation": explanation,
        }

    def _get_impact(self, symbol: str, amount: float, cache: dict[str, float | None]) -> float | None:
        """Efecto de la compra sobre la cartera, para desempatar activos con el mismo puntaje."""
        if self.impact_scorer is None or amount <= 0:
            return None
        if symbol not in cache:
            cache[symbol] = self.impact_scorer(symbol, amount)
        return cache[symbol]

    def _load_analytics(self) -> dict:
        covariance_result = self.covariance_risk_contribution_service.calculate(top_n=5)
        if covariance_result.get("model_variant") == "covariance_aware":
            risk_result = covariance_result
        else:
            risk_result = self.risk_contribution_service.calculate(top_n=5)

        return {
            "factor_result": self.factor_exposure_service.calculate(),
            "worst_crisis": self.stress_fragility_service.get_worst_crisis(),
            "risk_result": risk_result,
        }

    def _build_crisis_points(self, analytics: dict) -> dict[str, float]:
        """Comprar un activo que cae menos que la cartera achica la perdida de la peor crisis; uno que cae mas, la agranda.

        El escenario le da la misma caida a todos los activos de un tipo. La volatilidad la reparte entre
        ellos sin cambiar el total: no importa cuanto se tiene de cada uno, sino cuanto se mueve.
        """
        crisis = analytics.get("worst_crisis")
        if not crisis:
            return {}
        volatility = {
            item["symbol"]: float(item["volatility_proxy"])
            for item in analytics.get("risk_result", {}).get("items", [])
            if item.get("volatility_proxy") and not item.get("used_volatility_fallback")
        }
        # Valor y valor por volatilidad de cada grupo de activos con la misma caida.
        groups: dict[float, list[float]] = {}
        for symbol, asset in crisis["assets"].items():
            if symbol in volatility:
                group = groups.setdefault(round(asset["change"], 4), [0.0, 0.0])
                group[0] += asset["market_value"]
                group[1] += asset["market_value"] * volatility[symbol]

        points = {}
        lowest, highest = self.VOLATILITY_FACTOR_RANGE
        for symbol, asset in crisis["assets"].items():
            change = asset["change"]
            if symbol in volatility:
                value, weighted = groups[round(change, 4)]
                change *= min(highest, max(lowest, volatility[symbol] * value / weighted)) if weighted else 1.0
            relative = (change - crisis["change"]) / abs(crisis["change"])
            points[symbol] = max(-1.0, min(1.0, relative)) * self.MAX_CRISIS_POINTS
        return points

    def _score_candidate(self, position: NormalizedPosition, bucket: str, monthly_plan: dict, analytics: dict) -> tuple[float, list[str]]:
        score = 4.0
        reasons = [f"block_match:{bucket}"]

        underrepresented = [str(item).strip().lower() for item in analytics.get("factor_result", {}).get("underrepresented_factors", [])]
        risk_by_symbol = {
            str(item.get("symbol")): float(item.get("contribution_pct") or 0.0)
            for item in analytics.get("risk_result", {}).get("items", [])
        }
        avoided_buckets = {str(item.get("bucket") or "") for item in monthly_plan.get("avoided_blocks", [])}

        if bucket == "defensive":
            if "defensive" in underrepresented:
                score += 2.0
                reasons.append("factor_defensive_gap")
            if self._is_defensive_like(position):
                score += 1.5
                reasons.append("defensive_sector_match")
        elif bucket == "dividend":
            if "dividend" in underrepresented:
                score += 2.0
                reasons.append("factor_dividend_gap")
            if self._is_dividend_like(position):
                score += 1.5
                reasons.append("dividend_profile")
        elif bucket == "global_index":
            if self._is_global_index_like(position):
                score += 2.0
                reasons.append("stable_global_exposure")
        elif bucket == "fixed_income_ar":
            if self._is_local_fixed_income_like(position):
                score += 2.0
                reasons.append("local_fixed_income_match")
        elif bucket == "emerging":
            if self._is_emerging_like(position):
                score += 2.0
                reasons.append("emerging_diversification")
        elif bucket == "liquidity_ars":
            if self._is_liquidity_like(position):
                score += 1.5
                reasons.append("tactical_liquidity_match")

        if self._improves_geographic_diversification(position, monthly_plan):
            score += 1.25
            reasons.append("geographic_diversification")

        contribution_pct = risk_by_symbol.get(position.symbol)
        if contribution_pct is not None and contribution_pct <= 8.0:
            score += 1.5
            reasons.append("low_risk_contribution")
        elif contribution_pct is not None and contribution_pct >= 18.0:
            score -= 2.5
            reasons.append("high_risk_contribution")

        if "tech_growth" in avoided_buckets and self._is_tech_like(position):
            score -= 2.0
            reasons.append("avoided_block:tech_growth")
        if "argentina_local" in avoided_buckets and self._is_argentina_like(position):
            score -= 2.0
            reasons.append("avoided_block:argentina_local")
        if "local_crisis" in avoided_buckets and self._is_argentina_like(position):
            score -= 1.0
            reasons.append("avoided_block:local_crisis")

        return score, reasons

    @staticmethod
    def _position_matches_block(position: NormalizedPosition, bucket: str) -> bool:
        if bucket == "defensive":
            return CandidateAssetRankingService._is_defensive_like(position)
        if bucket == "dividend":
            return CandidateAssetRankingService._is_dividend_like(position)
        if bucket == "global_index":
            return CandidateAssetRankingService._is_global_index_like(position)
        if bucket == "fixed_income_ar":
            return CandidateAssetRankingService._is_local_fixed_income_like(position)
        if bucket == "emerging":
            return CandidateAssetRankingService._is_emerging_like(position)
        if bucket == "liquidity_ars":
            return CandidateAssetRankingService._is_liquidity_like(position)
        return False

    @staticmethod
    def _is_defensive_like(position: NormalizedPosition) -> bool:
        sector = str(position.sector or "").lower()
        strategic_bucket = str(position.strategic_bucket or "").lower()
        patrimonial_type = str(position.patrimonial_type or "").lower()
        return any(
            token in sector
            for token in ("defensivo", "defensive", "utilities", "salud", "health", "telecom", "consumo defensivo")
        ) or "defens" in strategic_bucket or "defens" in patrimonial_type

    @staticmethod
    def _is_dividend_like(position: NormalizedPosition) -> bool:
        sector = str(position.sector or "").lower()
        strategic_bucket = str(position.strategic_bucket or "").lower()
        patrimonial_type = str(position.patrimonial_type or "").lower()
        symbol = str(position.symbol or "").upper()
        return (
            "dividend" in strategic_bucket
            or "dividend" in patrimonial_type
            or any(token in sector for token in ("utilities", "telecom", "consumo defensivo", "defensive"))
            or symbol in {"KO", "PEP", "T", "VZ", "MCD", "XLU"}
        )

    @staticmethod
    def _is_global_index_like(position: NormalizedPosition) -> bool:
        """Fondos que replican un indice; los de paises emergentes tienen su propio bloque."""
        sector = unicodedata.normalize("NFKD", str(position.sector or "").lower()).encode("ascii", "ignore").decode()
        country = str(position.country or "").lower()
        symbol = str(position.symbol or "").upper()
        if country in CandidateAssetRankingService.EMERGING_COUNTRIES or country == "argentina":
            return False
        return sector.startswith("indice") or symbol in {
            "SPY", "VOO", "IVV", "DIA", "IEUR",
        }

    @staticmethod
    def _is_local_fixed_income_like(position: NormalizedPosition) -> bool:
        country = str(position.country or "").lower()
        return position.asset_type == "bond" and "argentina" in country

    @staticmethod
    def _is_emerging_like(position: NormalizedPosition) -> bool:
        country = str(position.country or "").lower()
        symbol = str(position.symbol or "").upper()
        return symbol in {"EEM", "EWZ", "MELI", "BABA"} or country in CandidateAssetRankingService.EMERGING_COUNTRIES

    @staticmethod
    def _is_liquidity_like(position: NormalizedPosition) -> bool:
        """Caucion, efectivo y fondos de liquidez. Un bono o un fondo de inversion en pesos no es liquidez."""
        return str(position.asset_type or "").lower() == "cash" or is_liquidity_symbol(position.symbol)

    @staticmethod
    def _is_tech_like(position: NormalizedPosition) -> bool:
        sector = str(position.sector or "").lower()
        return "tecnolog" in sector or "tech" in sector

    @staticmethod
    def _is_argentina_like(position: NormalizedPosition) -> bool:
        country = str(position.country or "").lower()
        return "argentina" in country

    @staticmethod
    def _improves_geographic_diversification(position: NormalizedPosition, monthly_plan: dict) -> bool:
        avoided_buckets = {str(item.get("bucket") or "") for item in monthly_plan.get("avoided_blocks", [])}
        return "argentina_local" in avoided_buckets and not CandidateAssetRankingService._is_argentina_like(position)

    @staticmethod
    def _build_explanation(flat_candidates: list[dict], worst_crisis: dict | None) -> str:
        if not flat_candidates:
            return "No hay activos candidatos elegibles dentro de los bloques recomendados actuales."
        blocks = ", ".join(f"«{label}»" for label in dict.fromkeys(item["block_label"] for item in flat_candidates))
        crisis = (
            f" Suman puntos los que caerían menos que tu cartera en la peor crisis («{worst_crisis['label']}»), "
            "según su volatilidad; los que caerían más, restan."
            if worst_crisis
            else ""
        )
        return f"Son activos que ya tenés y encajan en los bloques sugeridos: {blocks}.{crisis}"

    @staticmethod
    def _empty_result(monthly_plan: dict, explanation: str) -> dict:
        return {
            "capital_total": monthly_plan.get("capital_total", 0),
            "candidate_assets_count": 0,
            "candidate_assets": [],
            "by_block": [],
            "explanation": explanation,
        }

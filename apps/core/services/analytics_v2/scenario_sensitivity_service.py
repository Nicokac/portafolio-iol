from __future__ import annotations

from apps.core.services.analytics_v2.fund_mix import get_fund_mix, split_position
from apps.core.services.analytics_v2.helpers import normalize_country_label
from apps.core.services.analytics_v2.scenario_catalog import DEVALUATION_USD_ARS_CHANGE, ScenarioCatalogService
from apps.core.services.analytics_v2.schemas import NormalizedPosition


class ScenarioSensitivityService:
    """Motor heuristico de sensibilidad por activo para escenarios MVP."""

    EMERGING_COUNTRIES = frozenset({"Argentina", "Brasil", "China", "EM", "Latam"})
    # Bonos argentinos que pagan en dolares: soberanos y corporativos. Los CER pagan en pesos.
    DOLLAR_BOND_SECTORS = frozenset({"soberano", "corporativo"})

    def __init__(self, catalog_service: ScenarioCatalogService | None = None):
        self.catalog_service = catalog_service or ScenarioCatalogService()

    def resolve_asset_sensitivity(self, scenario_key: str, position: NormalizedPosition) -> dict:
        self.catalog_service.require_scenario(scenario_key)

        handlers = {
            "spy_down_10": self._spy_down_10,
            "spy_down_20": self._spy_down_20,
            "tech_shock": self._tech_shock,
            "argentina_stress": self._argentina_stress,
            "ars_devaluation": self._ars_devaluation,
            "em_stress": self._em_stress,
            "usa_rates_up_200bps": self._usa_rates_up_200bps,
        }
        handler = handlers[scenario_key]
        mix = get_fund_mix(position.symbol)
        if mix is None:
            return handler(position)
        multiplier = 0.0
        for part, asset in split_position(position, mix):
            change = handler(asset)["shock_multiplier"]
            multiplier += part.weight * change * (part.fall_share if change < 0 else 1.0)
        return self._response(round(multiplier, 4), "fund_mix")

    def _spy_down_10(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position):
            return self._response(0.0, "cash_like")
        if self._is_us_equity(position):
            return self._response(-0.10, "equity_usa")
        if self._is_global_equity(position):
            return self._response(-0.06, "equity_global")
        if self._is_bond(position):
            return self._response(-0.02, "risk_off_spread")
        return self._response(0.0, "cash_like")

    def _spy_down_20(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position):
            return self._response(0.0, "cash_like")
        if self._is_us_equity(position):
            return self._response(-0.20, "equity_usa")
        if self._is_global_equity(position):
            return self._response(-0.12, "equity_global")
        if self._is_bond(position):
            return self._response(-0.04, "risk_off_spread")
        return self._response(0.0, "cash_like")

    def _tech_shock(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position):
            return self._response(0.0, "cash_like")
        if self._is_technology(position):
            return self._response(-0.18, "sector_technology")
        if self._is_us_equity(position):
            return self._response(-0.06, "equity_usa_secondary")
        return self._response(0.0, "non_tech_or_cash")

    def _argentina_stress(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position) or self._is_dollar_fund(position):
            return self._response(0.0, "cash_like")
        if normalize_country_label(position.country) == "Argentina":
            if self._is_bond(position):
                return self._response(-0.30, "country_argentina_bond")
            return self._response(-0.25, "country_argentina_equity")
        return self._response(0.0, "non_argentina")

    def _ars_devaluation(self, position: NormalizedPosition) -> dict:
        if self._is_priced_in_dollars(position):
            return self._response(DEVALUATION_USD_ARS_CHANGE, "usd_exposure")
        if self._is_cash_like(position):
            return self._response(0.0, "cash_like")
        if normalize_country_label(position.country) == "Argentina":
            return self._response(-0.08, "ars_local_assets")
        return self._response(0.0, "neutral_fx")

    def _em_stress(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position) or self._is_dollar_fund(position):
            return self._response(0.0, "cash_like")
        if normalize_country_label(position.country) in self.EMERGING_COUNTRIES:
            if self._is_bond(position):
                return self._response(-0.12, "em_bond")
            return self._response(-0.10, "em_equity")
        return self._response(0.0, "non_em")

    def _usa_rates_up_200bps(self, position: NormalizedPosition) -> dict:
        if self._is_cash_like(position):
            return self._response(0.0, "cash_like")
        if normalize_country_label(position.country) == "USA":
            if self._is_bond(position):
                return self._response(-0.10, "rates_usa_bond")
            if self._is_us_equity(position):
                return self._response(-0.05, "rates_usa_equity")
        return self._response(0.0, "non_usa_or_cash")

    @staticmethod
    def _response(multiplier: float, transmission_channel: str) -> dict:
        return {
            "shock_multiplier": multiplier,
            "transmission_channel": transmission_channel,
        }

    @staticmethod
    def _is_bond(position: NormalizedPosition) -> bool:
        asset_type = (position.asset_type or "").strip().lower()
        patrimonial = (position.patrimonial_type or "").strip().lower()
        return asset_type == "bond" or patrimonial == "bond"

    @staticmethod
    def _is_us_equity(position: NormalizedPosition) -> bool:
        return (
            normalize_country_label(position.country) == "USA"
            and (position.asset_type or "").strip().lower() in {"equity", "etf"}
        )

    @staticmethod
    def _is_global_equity(position: NormalizedPosition) -> bool:
        return (position.asset_type or "").strip().lower() in {"equity", "etf"}

    def _is_priced_in_dollars(self, position: NormalizedPosition) -> bool:
        """Su precio en pesos sigue al dolar, aunque se compre en pesos: CEDEARs y bonos en dolares."""
        if (position.currency or "").strip().upper() == "USD":
            return True
        if (position.instrument_type or "").strip().lower() == "cedears":
            return True
        country = normalize_country_label(position.country)
        if country == "Argentina":
            return self._is_bond(position) and (position.sector or "").strip().lower() in self.DOLLAR_BOND_SECTORS
        return country != "unknown"

    @staticmethod
    def _is_dollar_fund(position: NormalizedPosition) -> bool:
        """Sin ficha, un fondo en dolares se toma como liquidez: no cae con los activos argentinos."""
        return (position.asset_type or "").strip().lower() == "fci" and (position.currency or "").upper() == "USD"

    @staticmethod
    def _is_technology(position: NormalizedPosition) -> bool:
        sector = (position.sector or "").strip().lower()
        bucket = (position.strategic_bucket or "").strip().lower()
        return "tecnolog" in sector or "tech" in sector or bucket == "growth"

    @staticmethod
    def _is_cash_like(position: NormalizedPosition) -> bool:
        asset_type = (position.asset_type or "").strip().lower()
        sector = (position.sector or "").strip().lower()
        bucket = (position.strategic_bucket or "").strip().lower()
        return (
            asset_type == "cash" or
            bucket == "liquidez" or
            "liquidez" in sector or
            "cash mgmt" in sector
        )

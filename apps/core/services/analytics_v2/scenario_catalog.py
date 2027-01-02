from __future__ import annotations

from dataclasses import dataclass

from .schemas import ScenarioDefinition

# Cuanto sube el dolar en el escenario de devaluacion.
DEVALUATION_USD_ARS_CHANGE = 0.20


@dataclass(frozen=True)
class ScenarioCatalogEntry:
    definition: ScenarioDefinition
    category: str
    legacy_mapping_key: str | None = None
    usd_ars_change: float = 0.0

    def to_dict(self) -> dict:
        payload = self.definition.to_dict()
        payload["category"] = self.category
        payload["legacy_mapping_key"] = self.legacy_mapping_key
        payload["usd_ars_change"] = self.usd_ars_change
        return payload


SCENARIO_CATALOG: tuple[ScenarioCatalogEntry, ...] = (
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="spy_down_10",
            label="Caída del 10% en la bolsa de EE.UU.",
            description="Las acciones y fondos de EE.UU. bajan de forma moderada.",
        ),
        category="global_equity",
        legacy_mapping_key="equity_drop_15",
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="spy_down_20",
            label="Caída del 20% en la bolsa de EE.UU.",
            description="Las acciones y fondos de EE.UU. bajan con fuerza.",
        ),
        category="global_equity",
        legacy_mapping_key="equity_drop_15",
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="tech_shock",
            label="Caída de las tecnológicas",
            description="Bajan las tecnológicas y las acciones de crecimiento.",
        ),
        category="sector",
        legacy_mapping_key=None,
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="argentina_stress",
            label="Crisis argentina",
            description="Bajan los bonos, las acciones y los fondos argentinos.",
        ),
        category="country",
        legacy_mapping_key="argentina_crisis",
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="ars_devaluation",
            label="Devaluación del peso",
            description="El dólar sube 20%: lo que cotiza en dólares vale más pesos y lo local en pesos baja 8%.",
        ),
        category="fx",
        legacy_mapping_key="usd_plus_20",
        usd_ars_change=DEVALUATION_USD_ARS_CHANGE,
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="em_stress",
            label="Caída de los mercados emergentes",
            description="Bajan los mercados emergentes y su deuda, incluida la argentina.",
        ),
        category="emerging_markets",
        legacy_mapping_key=None,
    ),
    ScenarioCatalogEntry(
        definition=ScenarioDefinition(
            scenario_key="usa_rates_up_200bps",
            label="Suba de 2 puntos en las tasas de EE.UU.",
            description="Suben las tasas en EE.UU. y bajan los bonos y las acciones.",
        ),
        category="rates",
        legacy_mapping_key="usa_rates_up_200bps",
    ),
)


class ScenarioCatalogService:
    """Catalogo cerrado de escenarios MVP para scenario analysis."""

    def list_scenarios(self) -> list[dict]:
        return [entry.to_dict() for entry in SCENARIO_CATALOG]

    def get_scenario(self, scenario_key: str) -> dict | None:
        for entry in SCENARIO_CATALOG:
            if entry.definition.scenario_key == scenario_key:
                return entry.to_dict()
        return None

    def require_scenario(self, scenario_key: str) -> dict:
        scenario = self.get_scenario(scenario_key)
        if scenario is None:
            raise ValueError(f"Unknown scenario_key: {scenario_key}")
        return scenario

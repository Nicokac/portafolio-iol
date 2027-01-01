from datetime import date, timedelta
from typing import Dict, List

from django.db.models import Max, Min
from django.utils import timezone

from apps.core.services.flujos_externos import get_cobertura, get_flujos
from apps.core.services.ganancias_activos import get_ganancias
from apps.core.services.patrimonio_history import build_patrimonio_series, dia_local
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


class AttributionService:
    """Cuanto aporto cada activo al resultado, sin contar compras ni ventas como ganancia o perdida."""

    def calculate_attribution(self, days: int = 30) -> Dict:
        end_date = timezone.now()
        start_date = end_date - timedelta(days=days)

        date_bounds = ActivoPortafolioSnapshot.objects.filter(
            fecha_extraccion__range=(start_date, end_date)
        ).aggregate(
            first_date=Min("fecha_extraccion"),
            last_date=Max("fecha_extraccion"),
        )
        if not date_bounds["first_date"]:
            return {}
        desde, hasta = dia_local(date_bounds["first_date"]), dia_local(date_bounds["last_date"])
        ganancias = get_ganancias(desde, hasta)
        if not ganancias:
            return {}
        total_initial = sum(fila["inicial"] for fila in ganancias["activos"])
        if total_initial <= 0:
            return {}

        params = ParametroActivo.objects.in_bulk(
            [fila["simbolo"] for fila in ganancias["activos"]], field_name="simbolo"
        )
        by_asset = [
            self._build_asset(fila, total_initial, params.get(fila["simbolo"])) for fila in ganancias["activos"]
        ]
        cubierto = self._movimientos_cubiertos(desde, hasta)
        return {
            "period_days": days,
            "start_date": desde.isoformat(),
            "end_date": hasta.isoformat(),
            # Sin todos los movimientos, una compra puede figurar como ganancia.
            "movements_covered": cubierto,
            "unexplained_symbols": ganancias["sin_explicar"],
            "by_asset": by_asset,
            "top_contributors": by_asset[:5],
            "bottom_contributors": by_asset[::-1][:5],
            "by_sector": self._aggregate_contribution(by_asset, "sector"),
            "by_country": self._aggregate_contribution(by_asset, "country"),
            "by_patrimonial_type": self._aggregate_contribution(by_asset, "patrimonial_type"),
            "flows": self._calculate_flow_attribution(desde, hasta, ganancias["activos"], cubierto),
        }

    @staticmethod
    def _movimientos_cubiertos(desde: date, hasta: date) -> bool:
        cobertura = get_cobertura()
        margen = timedelta(days=1)
        return bool(cobertura and cobertura[0] <= desde + margen and cobertura[1] >= hasta - margen)

    @staticmethod
    def _build_asset(fila: Dict, total_initial: float, param: ParametroActivo | None) -> Dict:
        return {
            "symbol": fila["simbolo"],
            "start_value": round(fila["inicial"], 2),
            "end_value": round(fila["final"], 2),
            "purchases": round(fila["compras"], 2),
            "sales": round(fila["ventas"], 2),
            "income": round(fila["cobros"], 2),
            "gain": round(fila["ganancia"], 2),
            "weight_pct": round(fila["inicial"] / total_initial * 100, 2),
            "return_pct": round(fila["pct"], 2) if fila["pct"] is not None else None,
            "contribution_pct": round(fila["ganancia"] / total_initial * 100, 2),
            "sector": param.sector if param else "Sin clasificar",
            "country": param.pais_exposicion if param else "Sin clasificar",
            "patrimonial_type": param.tipo_patrimonial if param else "Sin clasificar",
        }

    @staticmethod
    def _aggregate_contribution(by_asset: List[Dict], field_name: str) -> Dict[str, float]:
        bucket = {}
        for item in by_asset:
            key = item[field_name]
            bucket[key] = bucket.get(key, 0.0) + item["contribution_pct"]
        return {key: round(value, 2) for key, value in bucket.items()}

    @staticmethod
    def _calculate_flow_attribution(desde: date, hasta: date, activos: List[Dict], cubierto: bool) -> Dict:
        series = build_patrimonio_series((timezone.now().date() - desde).days + 1)
        series = series.loc[desde.isoformat() : hasta.isoformat()]
        if len(series) < 2:
            return {}

        initial, final = float(series.iloc[0]), float(series.iloc[-1])
        flow_effect = None
        # Sin aportes ni retiros importados no se puede separar el mercado de los flujos.
        if cubierto:
            flujos = get_flujos(series.index[0].date(), series.index[-1].date())
            flow_effect = sum(flujo["monto"] or 0 for flujo in flujos) / initial * 100
        total_period_return = (final / initial - 1) * 100
        buys, sells = sum(fila["compras"] for fila in activos), sum(fila["ventas"] for fila in activos)
        return {
            "total_period_return_pct": round(total_period_return, 2),
            "market_return_pct": round(total_period_return - flow_effect, 2) if flow_effect is not None else None,
            "flow_effect_pct": round(flow_effect, 2) if flow_effect is not None else None,
            "buy_flows": round(buys, 2),
            "sell_flows": round(sells, 2),
            "net_flows": round(buys - sells, 2),
        }

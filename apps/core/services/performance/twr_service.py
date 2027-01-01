from typing import Dict

from apps.core.services.patrimonio_history import build_patrimonio_series, net_returns


class TWRService:
    """Variacion encadenada del patrimonio.

    Descuenta los aportes y retiros importados desde la planilla de IOL. Comprar o vender un activo no
    es un aporte: la plata pasa de la liquidez al activo y el patrimonio no cambia.
    """

    DAYS_PER_YEAR = 365
    # Anualizar pocos dias multiplica el ruido.
    MIN_DAYS_TO_ANNUALIZE = 60

    def calculate_twr(self, days: int = 30) -> Dict[str, float | None]:
        series = build_patrimonio_series(days)
        if len(series) < 2:
            return {}

        total = float((1 + net_returns(series).dropna()).prod()) - 1
        span_days = int((series.index[-1] - series.index[0]).days)
        annualized = None
        if span_days >= self.MIN_DAYS_TO_ANNUALIZE:
            annualized = round(((1 + total) ** (self.DAYS_PER_YEAR / span_days) - 1) * 100, 2)

        return {
            "twr_total_return": round(total * 100, 2),
            "twr_annualized_return": annualized,
            "twr_periods": len(series) - 1,
        }

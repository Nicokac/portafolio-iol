from typing import Dict

from apps.core.services.patrimonio_history import build_patrimonio_series


class TWRService:
    """Variacion encadenada del patrimonio.

    No descuenta aportes ni retiros, porque IOL no los informa. Comprar o vender un activo no es un
    aporte: la plata pasa de la liquidez al activo y el patrimonio no cambia.
    """

    DAYS_PER_YEAR = 365
    # Anualizar pocos dias multiplica el ruido.
    MIN_DAYS_TO_ANNUALIZE = 60

    def calculate_twr(self, days: int = 30) -> Dict[str, float | None]:
        series = build_patrimonio_series(days)
        if len(series) < 2:
            return {}

        total = float(series.iloc[-1] / series.iloc[0]) - 1
        span_days = int((series.index[-1] - series.index[0]).days)
        annualized = None
        if span_days >= self.MIN_DAYS_TO_ANNUALIZE:
            annualized = round(((1 + total) ** (self.DAYS_PER_YEAR / span_days) - 1) * 100, 2)

        return {
            "twr_total_return": round(total * 100, 2),
            "twr_annualized_return": annualized,
            "twr_periods": len(series) - 1,
        }

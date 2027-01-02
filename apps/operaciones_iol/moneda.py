"""Moneda de cada operacion: IOL no siempre la informa."""
from apps.core.services.account_valuation import normalize_currency
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

_US_MARKETS = {'NYSE', 'NASDAQ', 'AMEX'}


def is_usd_operation(op, usd_symbols=frozenset()) -> bool:
    """IOL no siempre informa la moneda: se deduce del simbolo (`KO US$`), el mercado o el fondo."""
    simbolo = str(getattr(op, 'simbolo', '') or '').strip().upper()
    return (
        normalize_currency(getattr(op, 'moneda', '')) == 'USD'
        or simbolo.endswith('US$')
        or str(getattr(op, 'mercado', '') or '').strip().upper() in _US_MARKETS
        or simbolo in usd_symbols
    )


def get_usd_symbols() -> frozenset:
    """Activos de la cartera, actual o pasada, que cotizan en dolares."""
    return frozenset(
        ActivoPortafolioSnapshot.objects.filter(moneda__in=('dolar_Estadounidense', 'USD'))
        .order_by()
        .values_list('simbolo', flat=True)
        .distinct()
    )

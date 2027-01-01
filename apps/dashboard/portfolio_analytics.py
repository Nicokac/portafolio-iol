from decimal import Decimal
from typing import Dict, List

from dateutil.relativedelta import relativedelta
from django.utils import timezone

from apps.core.services.account_valuation import normalize_currency
from apps.dashboard.operation_execution import classify_operation_type, get_effective_operation_amount
from apps.operaciones_iol.models import OperacionIOL
from apps.parametros.models import ConfiguracionDashboard

_APORTE_MENSUAL_OBJETIVO_DEFAULT = Decimal('50000')
_ESTADOS_TERMINADA = ['terminada', 'Terminada', 'TERMINADA']
_MAX_RECENT_OPERATIONS = 5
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


def _process_operaciones(
    operaciones_list: list,
    aporte_mensual_objetivo: Decimal,
    *,
    usd_ars_rate: Decimal | None = None,
    usd_symbols=frozenset(),
) -> Dict:
    """Procesa una lista de operaciones y calcula metricas, en pesos. Funcion pura."""
    monto_compras = Decimal('0')
    monto_ventas = Decimal('0')
    dividendos_mes = Decimal('0')
    suscripciones_fci_mes = Decimal('0')
    rescates_fci_mes = Decimal('0')
    compras_count = 0
    ventas_count = 0
    dividendos_count = 0
    suscripciones_fci_count = 0
    rescates_fci_count = 0
    amortizaciones = Decimal('0')
    ejecutadas_count = 0
    recent_operations: List[Dict] = []

    for op in operaciones_list:
        operation_type_key = classify_operation_type(op.tipo)
        original_amount = get_effective_operation_amount(op)
        if original_amount == 0 and operation_type_key in {'dividend', 'other'}:
            # IOL informa cada pago en dos filas, una por moneda: la que no se uso llega sin monto.
            continue
        is_usd = is_usd_operation(op, usd_symbols)
        effective_amount = original_amount * (usd_ars_rate or 1) if is_usd else original_amount
        ejecutadas_count += 1

        if operation_type_key == 'buy':
            compras_count += 1
            monto_compras += effective_amount
        elif operation_type_key == 'sell':
            ventas_count += 1
            monto_ventas += effective_amount
        elif operation_type_key == 'dividend':
            dividendos_count += 1
            dividendos_mes += effective_amount
        elif operation_type_key == 'fci_subscription':
            suscripciones_fci_count += 1
            suscripciones_fci_mes += effective_amount
        elif operation_type_key == 'fci_redemption':
            rescates_fci_count += 1
            rescates_fci_mes += effective_amount
        elif 'amortizac' in str(op.tipo or '').lower():
            amortizaciones += effective_amount

        if len(recent_operations) < _MAX_RECENT_OPERATIONS:
            event_at = op.fecha_operada or op.fecha_orden
            recent_operations.append({
                'numero': op.numero,
                'simbolo': op.simbolo,
                'tipo': op.tipo,
                'tipo_key': operation_type_key,
                'estado': op.estado_actual or op.estado,
                'fecha_label': timezone.localtime(event_at).strftime('%d/%m/%Y %H:%M') if event_at else '',
                'monto': original_amount,
                'es_usd': is_usd,
                'plazo': op.plazo or '',
                'moneda': op.moneda or '',
            })

    aporte_ejecutado = monto_compras - monto_ventas
    aporte_pendiente = aporte_mensual_objetivo - aporte_ejecutado

    return {
        'compras_mes': monto_compras,
        'ventas_mes': monto_ventas,
        'compras_count': compras_count,
        'ventas_count': ventas_count,
        'dividendos_mes': dividendos_mes,
        'dividendos_count': dividendos_count,
        'suscripciones_fci_mes': suscripciones_fci_mes,
        'suscripciones_fci_count': suscripciones_fci_count,
        'rescates_fci_mes': rescates_fci_mes,
        'rescates_fci_count': rescates_fci_count,
        'amortizaciones': amortizaciones,
        'operaciones_ejecutadas_count': ejecutadas_count,
        'aporte_mensual_ejecutado': aporte_ejecutado,
        'aporte_pendiente': max(Decimal('0'), aporte_pendiente),
        'recent_operations': recent_operations,
    }


def build_analytics_mensual(
    *, usd_ars_rate: Decimal | None = None, usd_symbols=frozenset(), days: int | None = None
) -> Dict:
    """Metricas de operaciones ejecutadas en el mes actual, o en los ultimos `days` dias."""
    hoy = timezone.now()
    inicio_mes = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    fin_mes = (inicio_mes + relativedelta(months=1)) - timezone.timedelta(seconds=1)
    if days is not None:
        inicio_mes, fin_mes = hoy - timezone.timedelta(days=days), hoy

    operaciones_mes = OperacionIOL.objects.filter(
        fecha_operada__gte=inicio_mes,
        fecha_operada__lte=fin_mes,
        estado__in=_ESTADOS_TERMINADA,
    )

    if not operaciones_mes.exists():
        operaciones_mes = OperacionIOL.objects.filter(
            fecha_orden__gte=inicio_mes,
            fecha_orden__lte=fin_mes,
            estado__in=_ESTADOS_TERMINADA,
        )

    operaciones_list = list(operaciones_mes.order_by('-fecha_operada', '-fecha_orden'))

    try:
        config = ConfiguracionDashboard.objects.get(clave='contribucion_mensual')
        aporte_mensual_objetivo = Decimal(str(float(config.valor)))
    except (ConfiguracionDashboard.DoesNotExist, ValueError):
        aporte_mensual_objetivo = _APORTE_MENSUAL_OBJETIVO_DEFAULT

    return _process_operaciones(
        operaciones_list, aporte_mensual_objetivo, usd_ars_rate=usd_ars_rate, usd_symbols=usd_symbols
    )

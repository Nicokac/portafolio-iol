from __future__ import annotations

from decimal import Decimal
from typing import Iterable
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.core.models import SensitiveActionAudit
from apps.operaciones_iol.models import OperacionIOL
from apps.operaciones_iol.moneda import is_usd_operation


TIPOS = (
    ('', 'Todos'),
    ('compras', 'Compras'),
    ('ventas', 'Ventas'),
    ('cobros', 'Dividendos y rentas'),
    ('fondos', 'Fondos'),
)
_SUFIJO_COBRO_DOLAR = ' US$'
_FONDOS = Q(tipo__icontains='fci')
_FILTRO_POR_TIPO = {
    'compras': (Q(tipo__iexact='compra') | Q(tipo__istartswith='suscripci')) & ~_FONDOS,
    'ventas': Q(tipo__iexact='venta'),
    'cobros': Q(tipo__istartswith='pago'),
    'fondos': _FONDOS,
}

_OBSERVED_COST_HIGH_PCT = Decimal('1.00')
_OBSERVED_COST_WATCH_PCT = Decimal('0.40')


def normalize_operation_filters(params) -> dict:
    params = params or {}
    tipo = str(params.get('tipo') or '').strip()
    return {
        'buscar': str(params.get('buscar') or '').strip()[:50],
        'tipo': tipo if tipo in _FILTRO_POR_TIPO else '',
        'fecha_desde': _normalizar_fecha(params.get('fecha_desde')),
        'fecha_hasta': _normalizar_fecha(params.get('fecha_hasta')),
    }


def _normalizar_fecha(valor) -> str:
    try:
        fecha = parse_date(str(valor or '').strip())
    except ValueError:
        return ''
    return fecha.isoformat() if fecha else ''


def apply_operation_filters(queryset: QuerySet[OperacionIOL], filters: dict) -> QuerySet[OperacionIOL]:
    """El numero desempata: muchas operaciones importadas comparten la hora y la paginacion las repetiria."""
    buscar = filters.get('buscar') or ''
    if buscar.isdigit():
        queryset = queryset.filter(numero__icontains=buscar)
    elif buscar:
        exacto = queryset.filter(Q(simbolo__iexact=buscar) | Q(simbolo__iexact=f'{buscar}{_SUFIJO_COBRO_DOLAR}'))
        queryset = exacto if exacto.exists() else queryset.filter(simbolo__istartswith=buscar)
    if filters.get('tipo'):
        queryset = queryset.filter(_FILTRO_POR_TIPO[filters['tipo']])
    if filters.get('fecha_desde'):
        queryset = queryset.filter(fecha_orden__date__gte=filters['fecha_desde'])
    if filters.get('fecha_hasta'):
        queryset = queryset.filter(fecha_orden__date__lte=filters['fecha_hasta'])
    return queryset.order_by('-fecha_orden', '-id')


def build_operation_filter_context(filters: dict) -> dict:
    hoy = timezone.localdate()
    sin_fechas = {clave: filters.get(clave) or '' for clave in ('buscar', 'tipo')}
    fechas = {clave: filters.get(clave) or '' for clave in ('fecha_desde', 'fecha_hasta')}
    periodos = [
        {
            'nombre': nombre,
            'query_string': _armar_query({**sin_fechas, 'fecha_desde': desde}),
            'activo': fechas == {'fecha_desde': desde, 'fecha_hasta': ''},
        }
        for nombre, desde in (
            ('Este mes', hoy.replace(day=1).isoformat()),
            ('Este año', hoy.replace(month=1, day=1).isoformat()),
            ('Todo', ''),
        )
    ]
    return {
        'values': {**sin_fechas, **fechas},
        'has_active_filters': any([*sin_fechas.values(), *fechas.values()]),
        'query_string': _armar_query({**sin_fechas, **fechas}),
        'tipo_options': TIPOS,
        'periodos': periodos,
    }


def _armar_query(valores: dict) -> str:
    return urlencode({clave: valor for clave, valor in valores.items() if valor})


def get_simbolos_operados() -> list[str]:
    simbolos = OperacionIOL.objects.order_by().values_list('simbolo', flat=True).distinct()
    return sorted({_simbolo_base(simbolo) for simbolo in simbolos})


def _simbolo_base(simbolo: str) -> str:
    return str(simbolo or '').strip().removesuffix(_SUFIJO_COBRO_DOLAR)


def build_operation_row(operacion: OperacionIOL, usd_symbols=frozenset()) -> dict:
    monto = get_operation_amount(operacion)
    estado = str(operacion.estado_actual or operacion.estado or '')
    es_compra_venta = _clasificar(operacion.tipo) in {'compra', 'venta'}
    return {
        'operacion': operacion,
        'simbolo': _simbolo_base(operacion.simbolo),
        'signo': 'US$' if is_usd_operation(operacion, usd_symbols) else '$',
        'cantidad': operacion.cantidad_operada or operacion.cantidad,
        'precio': (operacion.precio_operado or operacion.precio) if es_compra_venta else None,
        'monto': monto,
        'nota': '' if monto else _explicar_sin_importe(operacion),
        'gasto_ars': operacion.aranceles_ars or None,
        'gasto_usd': operacion.aranceles_usd or None,
        'estado': '' if _esta_terminada(operacion) else estado.capitalize(),
    }


def get_operation_amount(operacion: OperacionIOL) -> Decimal | None:
    return next(
        (monto for monto in (operacion.monto_operado, operacion.monto_operacion, operacion.monto) if monto), None
    )


def _explicar_sin_importe(operacion: OperacionIOL) -> str:
    """IOL reparte un cobro en varias filas: la de los gastos y la del titulo que vence no llevan importe."""
    if operacion.cantidad_operada:
        return 'Recibiste títulos'
    if operacion.aranceles_ars or operacion.aranceles_usd:
        return 'Solo gastos'
    if 'amortiza' in operacion.tipo.lower():
        return 'Baja del título'
    return 'Sin importe'


def _esta_terminada(operacion: OperacionIOL) -> bool:
    return str(operacion.estado_actual or operacion.estado or '').strip().lower() == 'terminada'


def _clasificar(tipo: str) -> str:
    normalizado = str(tipo or '').strip().lower()
    if normalizado.startswith(('compra', 'suscripci')):
        return 'compra'
    if normalizado.startswith(('venta', 'rescat')):
        return 'venta'
    return 'cobro' if normalizado.startswith('pago') else 'otro'


def build_operation_totals(operaciones: Iterable[OperacionIOL], usd_symbols=frozenset()) -> dict:
    """Totales de lo terminado. Pesos y dolares van siempre por separado."""
    totales = {clave: {'ars': Decimal('0'), 'usd': Decimal('0')} for clave in ('compra', 'venta', 'cobro', 'gastos')}
    cantidad = 0
    for operacion in operaciones:
        cantidad += 1
        if not _esta_terminada(operacion):
            continue
        totales['gastos']['ars'] += operacion.aranceles_ars or 0
        totales['gastos']['usd'] += operacion.aranceles_usd or 0
        clase = _clasificar(operacion.tipo)
        if clase in totales:
            moneda = 'usd' if is_usd_operation(operacion, usd_symbols) else 'ars'
            totales[clase][moneda] += get_operation_amount(operacion) or 0
    return {
        'cantidad': cantidad,
        'tarjetas': [
            {'nombre': nombre, 'ayuda': ayuda, **totales[clave]}
            for clave, nombre, ayuda in (
                ('compra', 'Comprado', 'Incluye fondos'),
                ('venta', 'Vendido', 'Incluye fondos'),
                ('cobro', 'Cobrado', 'Dividendos, rentas y amortizaciones'),
                ('gastos', 'Comisiones y gastos', 'Los que informa IOL'),
            )
        ],
    }


def build_operation_execution_analytics_context(operaciones: Iterable[OperacionIOL], usd_symbols=frozenset()) -> dict:
    """Costo y ejecucion de las operaciones recientes, para Planeacion.

    El costo se mide solo con las operaciones en pesos: sumar pesos y dolares deforma el porcentaje.
    """
    operaciones = list(operaciones)
    con_gastos = [operacion for operacion in operaciones if operacion.aranceles_ars or operacion.aranceles_usd]
    partes = [len(operacion.operaciones_detalle or []) for operacion in operaciones]
    con_partes, fragmentadas = sum(1 for n in partes if n), sum(1 for n in partes if n > 1)
    en_pesos = [operacion for operacion in operaciones if not is_usd_operation(operacion, usd_symbols)]
    monto = sum((get_operation_amount(operacion) or 0 for operacion in en_pesos), Decimal('0'))
    gastos = sum((operacion.aranceles_ars or 0 for operacion in en_pesos), Decimal('0'))
    costo = _safe_percentage(gastos, monto)
    if not costo:
        estado = 'missing'
    elif costo >= _OBSERVED_COST_HIGH_PCT:
        estado = 'high'
    elif costo >= _OBSERVED_COST_WATCH_PCT:
        estado = 'watch'
    else:
        estado = 'low'
    return {
        'total_count': len(operaciones),
        'fee_visible_count': len(con_gastos),
        'fee_visible_pct': _safe_percentage(len(con_gastos), len(operaciones)),
        'fills_visible_count': con_partes,
        'fragmented_count': fragmentadas,
        'fragmented_pct': _safe_percentage(fragmentadas, con_partes),
        'fee_over_visible_amount_pct': costo,
        'observed_cost_status': estado,
    }


def build_operation_audit_summary_context(limit: int = 3) -> dict:
    tracked_actions = [
        ('sync_operaciones_filtered', 'Actualizar desde IOL'),
        ('enrich_operaciones_filtered_details', 'Completar detalles'),
        ('backfill_operaciones_filtered_country', 'Completar el país'),
    ]
    action_map = dict(tracked_actions)
    audits = (
        SensitiveActionAudit.objects.filter(action__in=action_map.keys())
        .select_related('user')
        .order_by('-created_at', '-id')
    )

    latest_by_action: dict[str, SensitiveActionAudit] = {}
    for audit in audits:
        if audit.action not in latest_by_action:
            latest_by_action[audit.action] = audit
        if len(latest_by_action) == len(tracked_actions):
            break

    rows = []
    for action_key, label in tracked_actions[:limit]:
        audit = latest_by_action.get(action_key)
        details = audit.details if audit else {}
        rows.append(
            {
                'action': action_key,
                'label': label,
                'status': audit.status if audit else 'missing',
                'status_label': _build_audit_status_label(audit.status if audit else 'missing'),
                'status_tone': _build_audit_status_tone(audit.status if audit else 'missing'),
                'user_label': audit.user.username if audit and audit.user else '-',
                'created_at_label': _format_audit_datetime(audit.created_at) if audit else 'Sin registros',
                'details': details,
                'filters_label': _build_audit_filters_label(details),
                'summary_label': _build_audit_summary_label(action_key, details, audit.status if audit else 'missing'),
                'failed_items_label': _build_audit_failed_items_label(action_key, details),
            }
        )

    success_count = sum(1 for row in rows if row['status'] == 'success')
    failed_count = sum(1 for row in rows if row['status'] == 'failed')
    missing_count = sum(1 for row in rows if row['status'] == 'missing')
    return {
        'rows': rows,
        'summary': {
            'tracked_count': len(rows),
            'success_count': success_count,
            'failed_count': failed_count,
            'missing_count': missing_count,
        },
    }


def get_operation_subset_for_detail_enrichment(
    queryset: QuerySet[OperacionIOL],
    *,
    page_number: int | str = 1,
    page_size: int = 25,
) -> list[OperacionIOL]:
    page = Paginator(queryset, page_size).get_page(page_number)
    return [operacion for operacion in page.object_list if not has_operation_detail(operacion)]


def get_operation_subset_for_country_backfill(
    queryset: QuerySet[OperacionIOL],
    *,
    page_number: int | str = 1,
    page_size: int = 25,
) -> list[OperacionIOL]:
    page = Paginator(queryset, page_size).get_page(page_number)
    return [operacion for operacion in page.object_list if not str(operacion.pais_consulta or '').strip()]


def has_operation_detail(operacion: OperacionIOL) -> bool:
    return any(
        [
            bool(operacion.moneda),
            bool(operacion.estado_actual),
            bool(operacion.fecha_alta),
            bool(operacion.validez),
            bool(operacion.estados_detalle),
            bool(operacion.aranceles_detalle),
            bool(operacion.operaciones_detalle),
            operacion.monto_operacion is not None,
            operacion.aranceles_ars is not None,
            operacion.aranceles_usd is not None,
        ]
    )


def _safe_percentage(numerator, denominator) -> Decimal:
    if denominator <= 0:
        return Decimal('0')
    return (Decimal(numerator) / Decimal(denominator) * Decimal('100')).quantize(Decimal('0.01'))


def _build_audit_status_label(status: str) -> str:
    if status == 'success':
        return 'Bien'
    if status == 'failed':
        return 'Falló'
    return 'Sin registro'


def _build_audit_status_tone(status: str) -> str:
    if status == 'success':
        return 'success'
    if status == 'failed':
        return 'danger'
    return 'secondary'


def _format_audit_datetime(value) -> str:
    if value is None:
        return 'Sin registros'
    localized = timezone.localtime(value) if timezone.is_aware(value) else value
    return localized.strftime('%d/%m/%Y %H:%M')


def _build_audit_filters_label(details: dict) -> str:
    filters = details.get('filters') or {}
    parts = []
    if filters.get('buscar'):
        parts.append(f"Búsqueda {filters['buscar']}")
    if filters.get('tipo'):
        parts.append(dict(TIPOS).get(filters['tipo'], filters['tipo']))
    if filters.get('numero'):
        parts.append(f"Número {filters['numero']}")
    if filters.get('estado') and filters['estado'] != 'todas':
        parts.append(f"Estado {filters['estado']}")
    if filters.get('pais') and filters['pais'] != 'argentina':
        parts.append(f"País {filters['pais']}")
    if filters.get('fecha_desde') or filters.get('fecha_hasta'):
        desde = filters.get('fecha_desde') or '...'
        hasta = filters.get('fecha_hasta') or '...'
        parts.append(f"Fechas {desde} a {hasta}")
    return ' · '.join(parts) if parts else 'Sin filtros'


def _build_audit_summary_label(action: str, details: dict, status: str) -> str:
    if status == 'missing':
        return 'Todavía no se usó'
    if action == 'sync_operaciones_filtered':
        return 'Se pidieron las operaciones a IOL'
    if action == 'enrich_operaciones_filtered_details':
        selected = details.get('selected_count', 0)
        success = details.get('success_count', 0)
        return f"Completadas {success} de {selected}"
    if action == 'backfill_operaciones_filtered_country':
        selected = details.get('selected_count', 0)
        resolved = details.get('resolved_count', 0)
        return f"Completadas {resolved} de {selected}"
    return 'Sin resumen'


def _build_audit_failed_items_label(action: str, details: dict) -> str:
    failed_numbers = details.get('failed_numbers') or []
    unresolved_numbers = details.get('unresolved_numbers') or []
    if action == 'enrich_operaciones_filtered_details' and failed_numbers:
        return f"Fallidas: {', '.join(map(str, failed_numbers[:3]))}"
    if action == 'backfill_operaciones_filtered_country' and unresolved_numbers:
        return f"Sin completar: {', '.join(map(str, unresolved_numbers[:3]))}"
    return ''

"""Valuacion en pesos de cuentas y posiciones en dolares.

IOL informa `totalEnPesos` para las cuentas argentinas (pesos + dolares), sin incluir
la cuenta de Estados Unidos. De ahi se deduce el tipo de cambio que aplica IOL, que es mas bajo
que el MEP. La app valua todo al MEP, que es al que se compran y venden dolares.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Max
from django.utils import timezone

from apps.core.models import MacroSeriesSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot

logger = logging.getLogger(__name__)

# Con saldos menores, el redondeo a centavos distorsiona el tipo de cambio deducido.
MIN_USD_FOR_IMPLIED_RATE = Decimal("10")
FALLBACK_RATE_SERIES = ("usdars_mep", "usdars_oficial")
# Un feriado largo no deja un hueco mayor.
MAX_MEP_AGE_DAYS = 7

_CURRENCY_ALIASES = {
    "ARS": "ARS",
    "peso_Argentino": "ARS",
    "USD": "USD",
    "dolar_Estadounidense": "USD",
}


def normalize_currency(moneda: str | None) -> str:
    normalized = str(moneda or "").strip()
    return _CURRENCY_ALIASES.get(normalized, normalized)


def _decimal(value) -> Decimal:
    return Decimal(str(value or 0))


def is_us_account(cuenta) -> bool:
    """Cuenta de Estados Unidos, que IOL no incluye en `totalEnPesos`."""
    return "estados_unidos" in str(getattr(cuenta, "tipo_cuenta", "") or "").lower()


def get_total_en_pesos(resumen: list) -> Decimal | None:
    for cuenta in resumen:
        total = getattr(cuenta, "total_en_pesos", None)
        if total is not None:
            return _decimal(total)
    return None


def get_implied_usd_ars_rate(resumen: list) -> Decimal | None:
    """Tipo de cambio que aplica IOL: (total en pesos - cuentas ARS) / cuentas USD locales."""
    total_en_pesos = get_total_en_pesos(resumen)
    if total_en_pesos is None:
        return None
    local_accounts = [cuenta for cuenta in resumen if not is_us_account(cuenta)]
    totals = {"ARS": Decimal("0"), "USD": Decimal("0")}
    for cuenta in local_accounts:
        currency = normalize_currency(cuenta.moneda)
        if currency in totals:
            totals[currency] += _decimal(getattr(cuenta, "total", 0))
    if totals["USD"] < MIN_USD_FOR_IMPLIED_RATE:
        return None
    rate = (total_en_pesos - totals["ARS"]) / totals["USD"]
    return rate.quantize(Decimal("0.01")) if rate > 0 else None


def get_usd_ars_rate(resumen: list, *, as_of: date | None = None) -> Decimal | None:
    """MEP del dia del resumen; si falta, el que aplica IOL; si no, el ultimo MEP u oficial guardado."""
    dia = as_of or _get_resumen_date(resumen) or timezone.localdate()
    mep = (
        MacroSeriesSnapshot.objects.filter(
            series_key="usdars_mep", value__gt=0, fecha__lte=dia, fecha__gte=dia - timedelta(days=MAX_MEP_AGE_DAYS)
        )
        .order_by("-fecha")
        .first()
    )
    if mep is not None:
        return _decimal(mep.value)
    implied = get_implied_usd_ars_rate(resumen)
    if implied is not None:
        return implied
    for series_key in FALLBACK_RATE_SERIES:
        rows = MacroSeriesSnapshot.objects.filter(series_key=series_key, value__gt=0)
        if as_of is not None:
            rows = rows.filter(fecha__lte=as_of)
        latest = rows.order_by("-fecha").first()
        if latest is not None:
            return _decimal(latest.value)
    return None


def _get_resumen_date(resumen: list) -> date | None:
    momentos = [cuenta.fecha_extraccion for cuenta in resumen if getattr(cuenta, "fecha_extraccion", None)]
    return timezone.localtime(max(momentos)).date() if momentos else None


def get_total_cuentas_ars(resumen: list, usd_ars_rate: Decimal | None) -> Decimal | None:
    """Total de todas las cuentas, con los dolares a `usd_ars_rate`. None si IOL no informo el total en pesos."""
    total = get_total_en_pesos(resumen)
    if not total:
        return None
    rate = usd_ars_rate or Decimal("1")
    implied = get_implied_usd_ars_rate(resumen)
    if implied is not None and usd_ars_rate:
        # IOL ya sumo los dolares locales a su tipo de cambio.
        dolares = sum(
            _decimal(getattr(cuenta, "total", 0))
            for cuenta in resumen
            if not is_us_account(cuenta) and normalize_currency(cuenta.moneda) == "USD"
        )
        total += dolares * (rate - implied)
    return total + get_us_account_total_usd(resumen) * rate


def convert_usd_positions_to_ars(portafolio: list, usd_ars_rate: Decimal | None) -> list:
    """Expresa en pesos las posiciones en dolares. Solo cambia las instancias en memoria."""
    for activo in portafolio:
        if normalize_currency(getattr(activo, "moneda", None)) != "USD":
            continue
        if not usd_ars_rate:
            logger.warning("No USD/ARS rate available: %s stays in USD", activo.simbolo)
            continue
        activo.valorizado = _decimal(activo.valorizado) * usd_ars_rate
        activo.ganancia_dinero = _decimal(activo.ganancia_dinero) * usd_ars_rate
    return portafolio


def convert_latest_positions_to_ars(portafolio: list) -> list:
    """Expresa en pesos las posiciones actuales, con el tipo de cambio del ultimo resumen de cuenta."""
    if not has_usd_positions(portafolio):
        return portafolio
    latest = ResumenCuentaSnapshot.objects.aggregate(latest=Max("fecha_extraccion"))["latest"]
    resumen = list(ResumenCuentaSnapshot.objects.filter(fecha_extraccion=latest)) if latest else []
    return convert_usd_positions_to_ars(portafolio, get_usd_ars_rate(resumen))


def has_usd_positions(portafolio: list) -> bool:
    return any(normalize_currency(getattr(activo, "moneda", None)) == "USD" for activo in portafolio)


def get_cash_a_liquidar_sin_caucion(
    pendiente_ars: Decimal, caucion: Decimal, *, sin_pendiente: Decimal = Decimal("0"), total: Decimal | None = None
) -> Decimal:
    """Pesos a liquidar sin la caucion, que IOL informa tambien como saldo a liquidar.

    `sin_pendiente` es todo lo demas (con la caucion) y `total` el que informa IOL: si al sumar el pendiente
    sobra una caucion, estaba incluida. Sin ese total, se supone incluida cuando el pendiente la cubre.
    """
    if caucion <= 0:
        return pendiente_ars
    if total:
        incluida = sin_pendiente + pendiente_ars - total >= caucion / 2
    else:
        incluida = pendiente_ars >= caucion
    return pendiente_ars - caucion if incluida else pendiente_ars


def get_us_account_titles_usd(resumen: list) -> Decimal:
    """Titulos de la cuenta de Estados Unidos, cuyo detalle por activo no se sincroniza."""
    return sum(
        (_decimal(getattr(cuenta, "titulos_valorizados", 0)) for cuenta in resumen if is_us_account(cuenta)),
        Decimal("0"),
    )


def extract_resumen_cash_components(resumen: list) -> dict[str, Decimal]:
    """Desglosa el cash disponible e inmediato por moneda a partir del resumen de cuentas."""
    cash_immediate_ars = Decimal('0')
    cash_immediate_usd = Decimal('0')
    cash_pending_ars = Decimal('0')
    cash_pending_usd = Decimal('0')
    fallback_cash_ars = Decimal('0')
    fallback_cash_usd = Decimal('0')
    total_broker_en_pesos = None

    for cuenta in resumen:
        currency_code = normalize_currency(cuenta.moneda)
        disponible = Decimal(cuenta.disponible or 0)
        if currency_code == 'ARS':
            fallback_cash_ars += disponible
        elif currency_code == 'USD':
            fallback_cash_usd += disponible

        if total_broker_en_pesos is None and getattr(cuenta, 'total_en_pesos', None) is not None:
            total_broker_en_pesos = Decimal(cuenta.total_en_pesos)

        saldos_detalle = getattr(cuenta, 'saldos_detalle', None) or []
        if not saldos_detalle:
            continue

        immediate_found = False
        for saldo_row in saldos_detalle:
            liquidacion = str(saldo_row.get('liquidacion') or '').strip()
            disponible_row = Decimal(str(saldo_row.get('disponible', 0) or 0))
            if liquidacion == 'inmediato':
                immediate_found = True
                if currency_code == 'ARS':
                    cash_immediate_ars += disponible_row
                elif currency_code == 'USD':
                    cash_immediate_usd += disponible_row
            else:
                if currency_code == 'ARS':
                    cash_pending_ars += disponible_row
                elif currency_code == 'USD':
                    cash_pending_usd += disponible_row

        if not immediate_found:
            if currency_code == 'ARS':
                cash_immediate_ars += disponible
            elif currency_code == 'USD':
                cash_immediate_usd += disponible

    if cash_immediate_ars == 0 and fallback_cash_ars > 0:
        cash_immediate_ars = fallback_cash_ars
    if cash_immediate_usd == 0 and fallback_cash_usd > 0:
        cash_immediate_usd = fallback_cash_usd

    return {
        'cash_immediate_ars': cash_immediate_ars,
        'cash_immediate_usd': cash_immediate_usd,
        'cash_pending_ars': cash_pending_ars,
        'cash_pending_usd': cash_pending_usd,
        'cash_disponible_ars': fallback_cash_ars,
        'cash_disponible_usd': fallback_cash_usd,
        'total_broker_en_pesos': total_broker_en_pesos or Decimal('0'),
    }


def get_us_account_total_usd(resumen: list) -> Decimal:
    return sum(
        (_decimal(getattr(cuenta, "total", 0)) for cuenta in resumen if is_us_account(cuenta)),
        Decimal("0"),
    )

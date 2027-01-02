"""Serie diaria del patrimonio en pesos, corregida.

Las fotos de `PortfolioSnapshot` anteriores al 20/03/2026 suman dolares como si fueran pesos, y la
del 19/03/2026 se guardo sin la liquidez. Esta serie se arma desde los resumenes de cuenta y usa las
fotos solo para los dias anteriores al primer resumen.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

import pandas as pd
from django.db.models import Min
from django.utils import timezone

from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    extract_resumen_cash_components,
    get_cash_a_liquidar_sin_caucion,
    get_total_cuentas_ars,
    get_total_en_pesos,
    get_us_account_titles_usd,
    get_usd_ars_rate,
    normalize_currency,
)
from apps.core.services.flujos_externos import get_flujos_por_fecha
from apps.portafolio_iol.models import ActivoPortafolioSnapshot, PortfolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot

# Viernes a martes: un fin de semana largo sigue siendo una sola rueda.
MAX_DAILY_GAP_DAYS = 4


def dia_local(momento):
    """Dia en hora argentina: lo sincronizado a la noche ya es el dia siguiente en UTC."""
    return timezone.localtime(momento).date()


def keep_latest_extraction(rows: list) -> list:
    """Un dia puede tener varias sincronizaciones: solo cuenta la ultima."""
    latest = max((row.fecha_extraccion for row in rows), default=None)
    return [row for row in rows if row.fecha_extraccion == latest]


def total_patrimonio_ars(resumen: list, portafolio: list, usd_ars_rate: Decimal | None) -> Decimal:
    """Total de todas las cuentas. `portafolio` ya debe estar en pesos; solo se usa si IOL no informo el total."""
    rate = usd_ars_rate or 1
    total_cuentas = get_total_cuentas_ars(resumen, usd_ars_rate)
    if total_cuentas is not None:
        return total_cuentas
    cash_ars = sum(c.disponible for c in resumen if normalize_currency(c.moneda) == "ARS")
    cash_usd = sum(c.disponible for c in resumen if normalize_currency(c.moneda) == "USD") * rate
    return sum(activo.valorizado for activo in portafolio) + cash_ars + cash_usd


def cash_a_liquidar_ars(
    resumen: list, caucion: Decimal, usd_ars_rate: Decimal | None, *, sin_pendiente: Decimal, total: Decimal | None
) -> Decimal:
    """Cash a liquidar de un dia, en pesos y dolares, sin repetir la caucion."""
    cash = extract_resumen_cash_components(resumen)
    pendiente_usd = cash["cash_pending_usd"] * (usd_ars_rate or 1)
    return pendiente_usd + get_cash_a_liquidar_sin_caucion(
        cash["cash_pending_ars"], caucion, sin_pendiente=sin_pendiente + pendiente_usd, total=total
    )


def _get_cuentas_del_dia(fecha) -> list:
    cuentas = [
        cuenta
        for cuenta in ResumenCuentaSnapshot.objects.filter(fecha_extraccion__date=fecha)
        if dia_local(cuenta.fecha_extraccion) == fecha
    ]
    return keep_latest_extraction(cuentas)


def get_titulos_eeuu_ars(fecha) -> Decimal:
    """Titulos de la cuenta de EE.UU. en un dia. `PortfolioSnapshot` los suma al total, sin un campo propio."""
    cuentas = _get_cuentas_del_dia(fecha)
    return get_us_account_titles_usd(cuentas) * (get_usd_ars_rate(cuentas, as_of=fecha) or 0)


def get_cash_a_liquidar_de_foto(snapshot: PortfolioSnapshot, *, sin_pendiente: Decimal) -> Decimal:
    """Cash a liquidar del dia de la foto, que tambien suma al total sin un campo propio."""
    cuentas = _get_cuentas_del_dia(snapshot.fecha)
    return cash_a_liquidar_ars(
        cuentas, snapshot.caucion_colocada or Decimal("0"), get_usd_ars_rate(cuentas, as_of=snapshot.fecha),
        sin_pendiente=sin_pendiente, total=snapshot.total_iol,
    )


def build_patrimonio_series(days: int = 365) -> pd.Series:
    """Patrimonio por dia con dato, sin rellenar los huecos."""
    end_date = timezone.now().date()
    start_date = end_date - timedelta(days=days)

    values = _totals_from_resumen(start_date, end_date)
    snapshots = PortfolioSnapshot.objects.filter(fecha__range=(start_date, end_date), total_iol__gt=0)
    if len(values) >= 2:
        first_resumen = ResumenCuentaSnapshot.objects.aggregate(first=Min("fecha_extraccion"))["first"]
        snapshots = snapshots.filter(fecha__lt=dia_local(first_resumen))
    else:
        values = {}
    values.update({fecha: float(total) for fecha, total in snapshots.values_list("fecha", "total_iol")})
    if not values:
        return pd.Series(dtype=float)
    return pd.Series(list(values.values()), index=pd.to_datetime(list(values)), dtype=float).sort_index()


def net_returns(series: pd.Series) -> pd.Series:
    """Variacion entre cada dato y el anterior, sin los aportes y retiros importados."""
    return (series - get_flujos_por_fecha(series.index)) / series.shift() - 1


def daily_returns(series: pd.Series) -> pd.Series:
    """Variaciones de una rueda a la siguiente. Un salto entre fechas alejadas no es un retorno diario."""
    if len(series) < 2:
        return pd.Series(dtype=float)
    gap_days = series.index.to_series().diff().dt.days
    returns = net_returns(series).where(gap_days <= MAX_DAILY_GAP_DAYS)
    return returns.replace([float("inf"), float("-inf")], float("nan")).dropna()


def _totals_from_resumen(start_date, end_date) -> dict:
    cuentas_por_dia = defaultdict(list)
    rows = ResumenCuentaSnapshot.objects.filter(fecha_extraccion__date__range=(start_date, end_date))
    for cuenta in rows:
        cuentas_por_dia[dia_local(cuenta.fecha_extraccion)].append(cuenta)

    totals = {}
    for fecha, cuentas in cuentas_por_dia.items():
        cuentas = keep_latest_extraction(cuentas)
        rate = get_usd_ars_rate(cuentas, as_of=fecha)
        portafolio = []
        if not get_total_en_pesos(cuentas):
            portafolio = keep_latest_extraction(
                list(ActivoPortafolioSnapshot.objects.filter(fecha_extraccion__date=fecha))
            )
            if not portafolio and any(cuenta.titulos_valorizados for cuenta in cuentas):
                continue  # Faltan las posiciones: el total seria solo el cash.
            convert_usd_positions_to_ars(portafolio, rate)
        total = float(total_patrimonio_ars(cuentas, portafolio, rate))
        if total > 0:
            totals[fecha] = total
    return totals

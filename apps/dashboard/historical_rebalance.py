import unicodedata
from collections import defaultdict
from datetime import date
from typing import Dict, List

from django.utils import timezone
from dateutil.relativedelta import relativedelta

from apps.core.models import PortfolioParameters
from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    get_total_cuentas_ars,
    get_us_account_titles_usd,
    get_usd_ars_rate,
    normalize_currency,
)
from apps.core.services.patrimonio_history import (
    MAX_DAILY_GAP_DAYS,
    cash_a_liquidar_ars,
    dia_local,
    keep_latest_extraction,
    total_patrimonio_ars,
)
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot


def build_portafolio_clasificado_fecha(portafolio_fecha) -> Dict[str, List[Dict]]:
    simbolos = [activo.simbolo for activo in portafolio_fecha]
    parametros = {p.simbolo: p for p in ParametroActivo.objects.filter(simbolo__in=simbolos)}

    liquidez = []
    fci_cash_management = []
    inversion = []

    for activo in portafolio_fecha:
        parametro = parametros.get(activo.simbolo)
        tipo_traducido = "Desconocido"
        if activo.tipo == "CEDEARS":
            tipo_traducido = "CEDEAR"
        elif activo.tipo == "ACCIONES":
            tipo_traducido = "Accion"
        elif activo.tipo == "TitulosPublicos":
            tipo_traducido = "Titulo Publico"
        elif activo.tipo == "FondoComundeInversion":
            tipo_traducido = "FCI"
        elif activo.tipo == "CAUCIONESPESOS":
            tipo_traducido = "Caucion"

        item = {
            "activo": activo,
            "tipo_traducido": tipo_traducido,
            "parametro": parametro,
        }

        if parametro and parametro.bloque_estrategico == "Liquidez":
            liquidez.append(item)
        elif parametro and parametro.bloque_estrategico == "FCI Cash Management":
            fci_cash_management.append(item)
        else:
            inversion.append(item)

    return {
        "liquidez": liquidez,
        "fci_cash_management": fci_cash_management,
        "inversion": inversion,
    }


def build_evolucion_historica(*, days: int = 30, max_points: int = 14) -> Dict[str, list]:
    fecha_fin = timezone.now()
    fecha_inicio = fecha_fin - relativedelta(days=days)

    portafolio_snapshots = ActivoPortafolioSnapshot.objects.filter(
        fecha_extraccion__gte=fecha_inicio,
        fecha_extraccion__lte=fecha_fin,
    ).order_by("fecha_extraccion")
    resumen_snapshots = ResumenCuentaSnapshot.objects.filter(
        fecha_extraccion__gte=fecha_inicio,
        fecha_extraccion__lte=fecha_fin,
    ).order_by("fecha_extraccion")

    portafolio_por_dia = defaultdict(list)
    for activo in portafolio_snapshots:
        portafolio_por_dia[dia_local(activo.fecha_extraccion)].append(activo)

    resumen_por_dia = defaultdict(list)
    for cuenta in resumen_snapshots:
        resumen_por_dia[dia_local(cuenta.fecha_extraccion)].append(cuenta)

    fechas_unicas = sorted(set(portafolio_por_dia.keys()) | set(resumen_por_dia.keys()))
    if len(fechas_unicas) < 2:
        return {
            "tiene_datos": False,
            "mensaje": "Aún no hay historial suficiente para mostrar evolución",
            "fechas": [],
            "total_iol": [],
            "liquidez_operativa": [],
            "portafolio_invertido": [],
            "cash_management": [],
        }

    fechas_a_procesar = fechas_unicas[-max_points:] if max_points and max_points > 0 else fechas_unicas

    fechas_str = []
    total_iol_vals = []
    liquidez_vals = []
    portafolio_vals = []
    cash_vals = []

    for fecha in fechas_a_procesar:
        portafolio_fecha = keep_latest_extraction(portafolio_por_dia.get(fecha, []))
        resumen_fecha = keep_latest_extraction(resumen_por_dia.get(fecha, []))
        usd_ars_rate = get_usd_ars_rate(resumen_fecha, as_of=fecha)
        convert_usd_positions_to_ars(portafolio_fecha, usd_ars_rate)
        rate = usd_ars_rate or 1

        cash_ars = sum(c.disponible for c in resumen_fecha if normalize_currency(c.moneda) == "ARS")
        cash_usd = sum(c.disponible for c in resumen_fecha if normalize_currency(c.moneda) == "USD") * rate
        total_iol = total_patrimonio_ars(resumen_fecha, portafolio_fecha, usd_ars_rate)

        portafolio_clasificado = build_portafolio_clasificado_fecha(portafolio_fecha)

        caucion_valor = sum(
            item["activo"].valorizado
            for item in portafolio_clasificado.get("liquidez", [])
            if item["tipo_traducido"] == "Caucion"
        )
        sin_pendiente = (
            sum(activo.valorizado for activo in portafolio_fecha) + cash_ars + cash_usd
            + get_us_account_titles_usd(resumen_fecha) * rate
        )
        liquidez_operativa = caucion_valor + cash_ars + cash_usd + cash_a_liquidar_ars(
            resumen_fecha, caucion_valor, usd_ars_rate, sin_pendiente=sin_pendiente,
            total=get_total_cuentas_ars(resumen_fecha, usd_ars_rate),
        )
        portafolio_invertido = sum(
            item["activo"].valorizado for item in portafolio_clasificado.get("inversion", [])
        )
        cash_management = sum(
            item["activo"].valorizado for item in portafolio_clasificado.get("fci_cash_management", [])
        )

        fechas_str.append(fecha.strftime("%Y-%m-%d"))
        total_iol_vals.append(float(total_iol))
        liquidez_vals.append(float(liquidez_operativa))
        portafolio_vals.append(float(portafolio_invertido))
        cash_vals.append(float(cash_management))

    return {
        "tiene_datos": True,
        "fechas": fechas_str,
        "total_iol": total_iol_vals,
        "liquidez_operativa": liquidez_vals,
        "portafolio_invertido": portafolio_vals,
        "cash_management": cash_vals,
    }


def build_huecos(fechas: List[str]) -> Dict:
    """Tramos del grafico sin datos, para no dibujarlos como si el patrimonio hubiera ido en linea recta."""
    dias = [date.fromisoformat(fecha) for fecha in fechas]
    huecos = [
        (desde, hasta) for desde, hasta in zip(dias, dias[1:]) if (hasta - desde).days > MAX_DAILY_GAP_DAYS
    ]
    if not huecos:
        return {"huecos": [], "huecos_texto": ""}
    desde, hasta = max(huecos, key=lambda hueco: hueco[1] - hueco[0])
    tramo = f"del {desde:%d/%m/%y} al {hasta:%d/%m/%y}"
    texto = (
        f"Línea punteada: sin datos {tramo}."
        if len(huecos) == 1
        else f"Línea punteada: {len(huecos)} tramos sin datos. El más largo, {tramo}."
    )
    return {"huecos": [desde.isoformat() for desde, _ in huecos], "huecos_texto": texto}


def get_objetivos_rebalanceo(params: PortfolioParameters | None = None) -> Dict[str, Dict[str, float]]:
    """Objetivos de liquidez (con los FCI de cash management) y por sector. Sin parametros usa los iniciales."""
    params = params or PortfolioParameters()
    liquidez = float(params.liquidez_target)
    return {
        "patrimonial": {
            "Liquidez": liquidez,
            "Invertido": 100.0 - liquidez,
        },
        "sectorial": params.get_sector_targets_dict(),
    }


def _sin_acentos(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFD", text) if not unicodedata.combining(char))


def mapear_sector_a_categoria(sector: str) -> str:
    mapeo = {
        "Indice": "ETF core",
        "ETF": "ETF core",
        "Soberano": "Bonos",
        "Corporativo": "Bonos",
        "Titulo Publico": "Bonos",
        "CER": "Bonos",
        "Consumo defensivo": "Defensivos",
        "Utilities": "Defensivos",
        "Salud": "Defensivos",
        "Argentina": "Argentina",
        "Tecnologia": "Tecnologia",
        "Tecnologia / E-commerce": "Tecnologia",
        "Tecnologia / Semiconductores": "Tecnologia",
    }
    return mapeo.get(_sin_acentos(str(sector)), sector)


def build_senales_rebalanceo(
    *,
    concentracion_patrimonial: Dict[str, float],
    concentracion_sectorial: Dict[str, float],
    latest_portafolio_data,
    objetivos: Dict[str, Dict[str, float]] | None = None,
    umbral_posicion_alta: float = 15.0,
    tolerancia: float = 5.0,
) -> Dict[str, list]:
    objetivos = objetivos or get_objetivos_rebalanceo()
    umbral_minimo = 2.0

    patrimonial_sobreponderado = []
    patrimonial_subponderado = []
    for categoria, actual in concentracion_patrimonial.items():
        objetivo = objetivos["patrimonial"].get(categoria, actual)
        if actual > objetivo + tolerancia:
            patrimonial_sobreponderado.append(
                {
                    "categoria": categoria,
                    "porcentaje": float(actual),
                    "objetivo": float(objetivo),
                    "diferencia": float(actual) - float(objetivo),
                }
            )
        elif actual < objetivo - tolerancia:
            patrimonial_subponderado.append(
                {
                    "categoria": categoria,
                    "porcentaje": float(actual),
                    "objetivo": float(objetivo),
                    "diferencia": float(objetivo) - float(actual),
                }
            )

    concentracion_agrupada = {}
    for sector, actual in concentracion_sectorial.items():
        categoria = mapear_sector_a_categoria(sector)
        concentracion_agrupada[categoria] = concentracion_agrupada.get(categoria, 0) + actual
    if concentracion_agrupada:
        # Una categoria con objetivo y sin posiciones tambien es un faltante.
        for categoria in objetivos["sectorial"]:
            concentracion_agrupada.setdefault(categoria, 0.0)

    sectorial_sobreponderado = []
    sectorial_subponderado = []
    for categoria, actual in concentracion_agrupada.items():
        objetivo = objetivos["sectorial"].get(categoria)
        if objetivo is not None:
            if actual > objetivo + tolerancia:
                sectorial_sobreponderado.append(
                    {
                        "sector": categoria,
                        "porcentaje": float(actual),
                        "objetivo": float(objetivo),
                        "diferencia": float(actual) - float(objetivo),
                    }
                )
            elif actual < objetivo - tolerancia:
                sectorial_subponderado.append(
                    {
                        "sector": categoria,
                        "porcentaje": float(actual),
                        "objetivo": float(objetivo),
                        "diferencia": float(objetivo) - float(actual),
                    }
                )
        elif actual < umbral_minimo:
            sectorial_subponderado.append(
                {
                    "sector": categoria,
                    "porcentaje": actual,
                    "objetivo": None,
                    "diferencia": umbral_minimo - actual,
                }
            )

    portafolio = latest_portafolio_data
    simbolos = [activo.simbolo for activo in portafolio]
    parametros = {p.simbolo: p for p in ParametroActivo.objects.filter(simbolo__in=simbolos)}
    activos_sin_metadata = []
    for activo in portafolio:
        parametro = parametros.get(activo.simbolo)
        if not parametro or not all(
            [
                parametro.sector != "N/A",
                parametro.bloque_estrategico != "N/A",
                parametro.pais_exposicion != "N/A",
                parametro.tipo_patrimonial != "N/A",
            ]
        ):
            activos_sin_metadata.append({"simbolo": activo.simbolo, "valorizado": float(activo.valorizado)})

    total_portafolio = sum(activo.valorizado for activo in portafolio)
    posiciones_altas = [
        {
            "simbolo": activo.simbolo,
            "peso": (activo.valorizado / total_portafolio * 100) if total_portafolio > 0 else 0,
            "valorizado": float(activo.valorizado),
        }
        for activo in portafolio
        if (activo.valorizado / total_portafolio * 100) > umbral_posicion_alta
    ]
    posiciones_altas.sort(key=lambda x: x["peso"], reverse=True)

    return {
        "patrimonial_sobreponderado": patrimonial_sobreponderado,
        "patrimonial_subponderado": patrimonial_subponderado,
        "sectorial_sobreponderado": sectorial_sobreponderado,
        "sectorial_subponderado": sectorial_subponderado,
        "activos_sin_metadata": activos_sin_metadata,
        "posiciones_mayor_peso": posiciones_altas,
    }

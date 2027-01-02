"""Actualiza todos los datos externos en un solo paso, desde la pagina o desde el comando diario."""
from __future__ import annotations

import logging
from typing import Dict, List

from django.utils import timezone

from apps.core.models import SensitiveActionAudit
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.ganancias_mensuales import get_precios_necesarios
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.iol_sync_service import IOLSyncService
from apps.core.services.local_macro_series_service import LocalMacroSeriesService

logger = logging.getLogger(__name__)

ACCION = "actualizar_todo"
_PASOS_IOL = {
    "estado_cuenta": "cuentas",
    "portafolio_argentina": "cartera",
    "operaciones": "operaciones",
    "portfolio_snapshot": "foto del día",
}


def actualizar_todo() -> List[Dict]:
    """Una fuente que falla no frena a las demas. Devuelve `{fuente, ok, fallas}` por cada una."""
    return [
        _ejecutar("IOL", _actualizar_iol),
        _ejecutar("Precios de tus activos", _actualizar_precios_activos),
        _ejecutar("Dólar, inflación y tasas", _actualizar_macro),
        _ejecutar("Precios del mercado", _actualizar_mercado),
    ]


def registrar_actualizacion_automatica(resultados: List[Dict]) -> None:
    """Sin usuario: asi la pagina distingue el comando diario del boton."""
    SensitiveActionAudit.objects.create(
        action=ACCION,
        status="success" if all(item["ok"] for item in resultados) else "failed",
        details={"resultados": resultados},
    )


def get_ultima_actualizacion_automatica() -> SensitiveActionAudit | None:
    return SensitiveActionAudit.objects.filter(action=ACCION, user__isnull=True).order_by("-created_at").first()


def _ejecutar(fuente: str, paso) -> Dict:
    try:
        fallas = paso()
    except Exception:
        logger.exception("Fallo la actualizacion de %s", fuente)
        fallas = ["error inesperado"]
    resultado = {"fuente": fuente, "ok": not fallas, "fallas": list(fallas)}
    if isinstance(fallas, dict) and fallas:
        resultado["motivos"] = fallas
    return resultado


def _actualizar_iol() -> List[str]:
    return [_PASOS_IOL.get(paso, paso) for paso, ok in IOLSyncService().sync_all().items() if not ok]


def _actualizar_precios_activos() -> Dict[str, str]:
    servicio = IOLHistoricalPriceService()
    motivos = get_motivos(servicio.sync_precios_activos())
    # La cartera guardada no detalla la cuenta de EE.UU.: lo que se tiene sale de las operaciones.
    hoy = timezone.localdate()
    en_eeuu = [item for item in get_precios_necesarios(hoy) if item["mercado"] != "bcba" and item["hasta"] == hoy]
    for item in servicio.sync_precios_de_periodos(en_eeuu):
        if item["estado"] == "fallo":
            motivos[item["simbolo"]] = item["detalle"]
    return motivos


def get_motivos(resultado: Dict[str, Dict]) -> Dict[str, str]:
    """Motivo de cada activo que fallo: queda en la auditoria, no en la pagina."""
    return {simbolo: item.get("error") or "-" for simbolo, item in resultado.items() if not item.get("success")}


def _actualizar_macro() -> List[str]:
    return _fallas(LocalMacroSeriesService().sync_all(), "title")


def _actualizar_mercado() -> List[str]:
    return _fallas(BenchmarkSeriesService().sync_all(outputsize="compact"), "symbol")


def _fallas(resultado: Dict[str, Dict], campo: str) -> List[str]:
    return [item.get(campo) or clave for clave, item in resultado.items() if not item.get("success", True)]

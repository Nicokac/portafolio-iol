"""Aporte mensual que usa Planeacion: editable, con un minimo fijado por el usuario."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Dict

from apps.parametros.models import ConfiguracionDashboard

MIN_MONTHLY_CONTRIBUTION = 400_000
MAX_MONTHLY_CONTRIBUTION = 1_000_000_000
CONTRIBUTION_QUERY_PARAM = "aporte"
CONFIG_KEY = "contribucion_mensual"


def get_default_monthly_contribution() -> int:
    """Aporte configurado; nunca menor al minimo."""
    raw = ConfiguracionDashboard.objects.filter(clave=CONFIG_KEY).values_list("valor", flat=True).first()
    try:
        configured = Decimal(str(raw)) if raw is not None else Decimal("0")
    except InvalidOperation:
        configured = Decimal("0")
    if not configured.is_finite():
        configured = Decimal("0")
    return max(int(configured), MIN_MONTHLY_CONTRIBUTION)


def _parse_amount(raw) -> int | None:
    """Acepta `450000`, `450.000`, `450.000,50` y `$ 450.000`; None si no es un monto."""
    text = str(raw or "").replace("$", "").replace(" ", "").strip()
    text = text.split(",")[0].replace(".", "")
    return int(text) if text.isascii() and text.isdigit() else None


def resolve_monthly_contribution(query_params=None) -> Dict:
    """Monto a planificar: el pedido en la URL o el configurado, con un aviso si se corrigio."""
    default = get_default_monthly_contribution()
    raw = query_params.get(CONTRIBUTION_QUERY_PARAM) if query_params else None
    result = {
        "amount": default,
        "minimum": MIN_MONTHLY_CONTRIBUTION,
        "is_custom": False,
        "warning": "",
    }
    if raw in (None, ""):
        return result

    requested = _parse_amount(raw)
    if requested is None or requested > MAX_MONTHLY_CONTRIBUTION:
        return {**result, "warning": "No pudimos leer ese monto. Usamos tu aporte habitual."}
    if requested < MIN_MONTHLY_CONTRIBUTION:
        return {
            **result,
            "amount": MIN_MONTHLY_CONTRIBUTION,
            "is_custom": True,
            "warning": "El aporte mínimo es de $400.000. Usamos ese monto.",
        }
    return {**result, "amount": requested, "is_custom": True}

from datetime import date, datetime, timedelta, timezone as dt_timezone

import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.core.models import IOLHistoricalPriceSnapshot, MacroSeriesSnapshot, SensitiveActionAudit
from apps.core.services import actualizacion_service
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.dashboard.estado_datos import build_fila
from apps.dashboard.selectors import get_estado_datos

HOY = date(2027, 1, 10)


@pytest.mark.parametrize(
    "hasta, consultado, estado",
    [
        (None, None, "falta"),
        (date(2027, 1, 3), None, "al_dia"),
        (date(2027, 1, 2), None, "atrasado"),
        (date(2027, 1, 2), datetime(2027, 1, 9, 12, tzinfo=dt_timezone.utc), "espera"),
        (date(2027, 1, 2), datetime(2027, 1, 2, 12, tzinfo=dt_timezone.utc), "atrasado"),
    ],
)
def test_row_status(hasta, consultado, estado):
    fila = build_fila(
        nombre="Dato", uso="", accion="macro", hasta=hasta, dias_maximos=7, hoy=HOY, consultado=consultado
    )
    assert fila["estado"] == estado


@pytest.fixture
def staff(client, db):
    client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
    return client


@pytest.fixture
def fuentes(monkeypatch):
    """Reemplaza todas las fuentes: ningun test sale a internet."""
    resultados = {
        "iol": {"estado_cuenta": True, "portafolio_argentina": True},
        "precios": {"AAPL": {"success": True, "simbolo": "AAPL"}},
        "macro": {"uva": {"success": True, "title": "UVA"}},
        "mercado": {"cedear_usa": {"success": True, "symbol": "SPY"}},
    }
    monkeypatch.setattr(actualizacion_service.IOLSyncService, "sync_all", lambda self: resultados["iol"])
    monkeypatch.setattr(actualizacion_service.LocalMacroSeriesService, "sync_all", lambda self: resultados["macro"])
    monkeypatch.setattr(
        actualizacion_service.BenchmarkSeriesService, "sync_all", lambda self, outputsize: resultados["mercado"]
    )
    monkeypatch.setattr(
        IOLHistoricalPriceService, "sync_precios_activos", lambda self: resultados["precios"]
    )
    return resultados


def test_page_names_what_is_missing(staff):
    hoy = timezone.localdate()
    MacroSeriesSnapshot.objects.create(
        series_key="uva", source="fx_json", external_id="uva", frequency="daily", fecha=hoy, value=1
    )
    vieja = MacroSeriesSnapshot.objects.create(
        series_key="usdars_mep",
        source="fx_json",
        external_id="usdars_mep",
        frequency="daily",
        fecha=hoy - timedelta(days=60),
        value=1,
    )
    MacroSeriesSnapshot.objects.filter(pk=vieja.pk).update(updated_at=timezone.now() - timedelta(days=60))

    response = staff.get(reverse("dashboard:ops"))
    estados = {fila["nombre"]: fila["estado"] for fila in response.context["estado"]["filas"]}

    assert (estados["UVA"], estados["Dólar MEP"], estados["Cartera y cuentas"]) == ("al_dia", "atrasado", "falta")
    assert "Dólar MEP" in response.context["estado"]["pendientes"]
    assert "Nunca corrió" in response.content.decode()


def test_update_all_reports_each_failure_and_keeps_going(staff, fuentes, monkeypatch):
    def falla(self):
        raise RuntimeError("detalle interno")

    monkeypatch.setattr(actualizacion_service.IOLSyncService, "sync_all", falla)
    fuentes["mercado"]["cedear_usa"]["success"] = False

    content = staff.post(reverse("dashboard:actualizar_todo"), follow=True).content.decode()

    assert "Actualizado, salvo: IOL (error inesperado); Precios del mercado (SPY)." in content
    assert "detalle interno" not in content
    assert SensitiveActionAudit.objects.get(action="actualizar_todo").status == "failed"


def test_update_all_requires_staff(client, db, fuentes):
    client.force_login(User.objects.create_user("comun", password="x"))
    assert client.post(reverse("dashboard:actualizar_todo")).status_code == 403


def test_only_the_command_counts_as_automatic(staff, fuentes):
    staff.post(reverse("dashboard:actualizar_todo"))
    assert get_estado_datos()["ultima_automatica"] is None

    call_command("actualizar_todo")
    assert get_estado_datos()["ultima_automatica"]["ok"] is True

    fuentes["iol"]["operaciones"] = False
    with pytest.raises(CommandError):
        call_command("actualizar_todo")
    assert get_estado_datos()["ultima_automatica"]["ok"] is False


def test_single_updates_return_to_the_page(staff, monkeypatch):
    monkeypatch.setattr("apps.dashboard.views.IOLSyncService.sync_all", lambda self: {})
    response = staff.post(reverse("dashboard:run_sync"), {"origen": "ops"})
    assert response["Location"] == reverse("dashboard:ops")


def test_asset_prices_can_be_updated_alone(staff, fuentes):
    fuentes["precios"]["GD30"] = {"success": False, "simbolo": "GD30", "error": "motivo"}

    content = staff.post(reverse("dashboard:sync_precios_activos"), follow=True).content.decode()

    assert "Precios de tus activos actualizados, salvo: GD30." in content
    auditoria = SensitiveActionAudit.objects.get(action="sync_precios_activos")
    assert (auditoria.status, auditoria.details["fallas"]) == ("failed", {"GD30": "motivo"})

    staff.post(reverse("dashboard:actualizar_todo"))
    resultados = SensitiveActionAudit.objects.get(action="actualizar_todo").details["resultados"]
    assert {"fuente": "Precios de tus activos", "ok": False, "fallas": ["GD30"], "motivos": {"GD30": "motivo"}} in resultados


def test_asset_prices_row_names_assets_without_prices(staff, monkeypatch):
    posiciones = [{"simbolo": s, "mercado": "bcba", "tipo": "ACCIONES", "descripcion": s} for s in ("GGAL", "YPFD")]
    monkeypatch.setattr(IOLHistoricalPriceService, "_get_latest_position_rows", staticmethod(lambda: posiciones))

    def fila():
        return next(item for item in get_estado_datos()["filas"] if item["nombre"] == "Precios de tus activos")

    assert (fila()["estado"], fila()["uso"]) == ("falta", "Riesgo por activo")

    hoy = timezone.localdate()
    IOLHistoricalPriceSnapshot.objects.create(simbolo="GGAL", mercado="BCBA", fecha=hoy, close=1)
    assert (fila()["estado"], fila()["uso"]) == ("al_dia", "Riesgo por activo. Faltan precios: GGAL, YPFD")

    for dias in range(1, 61):
        IOLHistoricalPriceSnapshot.objects.create(
            simbolo="GGAL", mercado="BCBA", fecha=hoy - timedelta(days=dias), close=1
        )
    assert fila()["uso"] == "Riesgo por activo. Faltan precios: YPFD"

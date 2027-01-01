"""Vigencia, caucion, exposicion, evolucion y actividad de Resumen (D-014)."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.dashboard.portfolio_analytics import _process_operaciones
from apps.dashboard.portfolio_enrichment import build_dashboard_kpis
from apps.dashboard.selectors import get_actividad_reciente, get_data_freshness, get_exposicion_resto
from apps.dashboard.tests.test_selectors import make_activo, make_resumen
from apps.operaciones_iol.models import OperacionIOL
from apps.parametros.models import ParametroActivo


def _op(tipo, simbolo, monto, mercado="BCBA"):
    return SimpleNamespace(
        numero="1", tipo=tipo, simbolo=simbolo, mercado=mercado, moneda="", estado="terminada", estado_actual="",
        fecha_operada=None, fecha_orden=None, plazo="", monto_operado=monto, monto_operacion=None, monto=None,
        cantidad_operada=None, precio_operado=None,
    )


def test_usd_operations_are_converted_and_empty_mirror_rows_ignored():
    result = _process_operaciones(
        [
            _op("Pago de Dividendos", "KO", None),
            _op("Pago de Dividendos", "KO US$", Decimal("2")),
            _op("Pago de Dividendos", "BAC", Decimal("1"), mercado="NYSE"),
            _op("Pago de Dividendos", "TECO2", Decimal("300")),
            _op("Suscripción FCI", "IOLDOLD", Decimal("10")),
            _op("Pago de Amortización", "TZXD6", Decimal("500")),
        ],
        Decimal("0"),
        usd_ars_rate=Decimal("1000"),
        usd_symbols=frozenset({"IOLDOLD"}),
    )

    assert result["dividendos_mes"] == Decimal("3300")
    assert result["dividendos_count"] == 3
    assert result["suscripciones_fci_mes"] == Decimal("10000")
    assert result["amortizaciones"] == Decimal("500")
    assert result["operaciones_ejecutadas_count"] == 5
    assert (result["recent_operations"][0]["monto"], result["recent_operations"][0]["es_usd"]) == (Decimal("2"), True)


@pytest.mark.parametrize("pendiente,esperado", [(1000, 0), (1500, 500), (300, 300)])
def test_caucion_is_not_repeated_as_cash_to_settle(pendiente, esperado):
    caucion = SimpleNamespace(
        simbolo="CAUCION", tipo="CAUCIONESPESOS", valorizado=Decimal("1000"), ganancia_dinero=Decimal("0")
    )
    resumen = [SimpleNamespace(
        moneda="peso_Argentino", disponible=Decimal("0"), total=Decimal("1000"), total_en_pesos=Decimal("1000"),
        saldos_detalle=[{"liquidacion": "hrs24", "disponible": pendiente}],
    )]
    clasificado = {
        "liquidez": [{"activo": caucion, "tipo_traducido": "Caución"}], "fci_cash_management": [], "inversion": [],
    }

    kpis = build_dashboard_kpis([caucion], clasificado, resumen)

    assert kpis["cash_a_liquidar_sin_caucion"] == Decimal(esperado)
    assert kpis["cash_a_liquidar_broker"] == Decimal(pendiente)


@pytest.mark.django_db
def test_exposure_rest_completes_one_hundred_percent():
    fecha = timezone.now()
    for simbolo, pais, valor in (("A", "USA", 50), ("B", "Argentina", 20), ("C", "EM", 20), ("D", None, 10)):
        make_activo(fecha, simbolo, Decimal(valor))
        if pais:
            ParametroActivo.objects.create(
                simbolo=simbolo, sector="x", bloque_estrategico="x", pais_exposicion=pais, tipo_patrimonial="Equity"
            )

    resto = get_exposicion_resto()

    assert resto["pct"] == pytest.approx(30)
    assert [(row["pais"], row["pct"]) for row in resto["detalle"]] == [("Emergentes", 20.0), ("Sin clasificar", 10.0)]


@pytest.mark.django_db
def test_freshness_flags_old_portfolio_and_macro_series():
    today = timezone.localdate()
    make_activo(timezone.now() - timedelta(days=5), "A", Decimal("1"))

    result = get_data_freshness({
        "usdars_oficial_date": today - timedelta(days=8),
        "uva_date": today - timedelta(days=7),
        "ipc_nacional_date": today - timedelta(days=60),
    })

    assert result["portfolio_is_stale"] is True
    assert [row["label"] for row in result["macro_stale_series"]] == ["Dólar oficial"]


@pytest.mark.django_db
def test_recent_activity_crosses_the_calendar_month():
    fecha = timezone.now() - timedelta(days=29)
    for numero, when in (("1", fecha), ("2", fecha - timedelta(days=5))):
        OperacionIOL.objects.create(
            numero=numero, fecha_orden=when, fecha_operada=when, tipo="Compra", estado="terminada",
            mercado="BCBA", simbolo="A", modalidad="x", monto_operado=Decimal("100"),
        )

    assert get_actividad_reciente(days=30)["compras_mes"] == Decimal("100")


@pytest.mark.django_db
def test_resumen_shows_dates_and_last_year_evolution(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("u", password="x"))
    for days in (200, 190):
        make_activo(timezone.now() - timedelta(days=days), "A", Decimal("100"))
        make_resumen(timezone.now() - timedelta(days=days), disponible=1)

    response = client.get(reverse("dashboard:dashboard"))

    assert response.context["evolucion_historica_obj"]["tiene_datos"] is True
    assert "atrasada 190 días" in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("data,destino", [({"origen": "resumen"}, "dashboard:dashboard"), ({}, "dashboard:ops")])
def test_macro_sync_returns_to_the_page_that_started_it(client, django_user_model, monkeypatch, data, destino):
    monkeypatch.setattr("apps.dashboard.views.LocalMacroSeriesService.sync_all", lambda self: {})
    client.force_login(django_user_model.objects.create_user("s", password="x", is_staff=True))

    response = client.post(reverse("dashboard:sync_local_macro"), data)

    assert response["Location"] == reverse(destino)

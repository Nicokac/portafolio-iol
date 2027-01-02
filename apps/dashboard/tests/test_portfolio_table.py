from datetime import date
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from apps.dashboard.portfolio_table import build_cartera_rows


def make_item(simbolo, valor, *, tipo="CEDEARS", tipo_traducido="CEDEAR", moneda="ARS", variacion=1.5, disponible=10, **extra):
    return {
        "activo": SimpleNamespace(
            simbolo=simbolo, descripcion=f"{simbolo} SA", tipo=tipo, cantidad=10, disponible_inmediato=disponible,
            valorizado=valor, variacion_diaria=variacion, ganancia_dinero=100, ganancia_porcentaje=12.5,
            ultimo_precio=1.1, ppc=1,
        ),
        "tipo_traducido": tipo_traducido,
        "moneda_traducida": moneda,
        "sector": "Tecnología",
        "pais_exposicion": "USA",
        "bloque_estrategico": "Growth",
        **extra,
    }


def build(**groups):
    kpis = {"total_patrimonio_modelado": 1000, "cash_disponible_broker": 50, "titulos_eeuu": 250}
    return {row["simbolo"]: row for row in build_cartera_rows(portafolio=groups, kpis=kpis)}


def test_rows_add_up_to_the_whole_patrimony_and_are_sorted():
    rows = build(inversion=[make_item("AAPL", 200), make_item("SPY", 400)], liquidez=[make_item("X", 100)])

    assert list(rows) == ["SPY", "EE.UU.", "AAPL", "X", "Cash"]
    assert sum(row["peso"] for row in rows.values()) == pytest.approx(100)
    assert rows["EE.UU."]["ganancia"] is None


def test_cash_to_settle_has_its_own_row():
    kpis = {"total_patrimonio_modelado": 1000, "cash_disponible_broker": 50, "cash_a_liquidar_sin_caucion": 150}
    rows = build_cartera_rows(portafolio={"inversion": [make_item("AAPL", 800)]}, kpis=kpis)

    assert [(row["simbolo"], row["peso"]) for row in rows] == [("AAPL", 80), ("A liquidar", 15), ("Cash", 5)]


def test_caucion_reports_a_rate_instead_of_a_loss():
    caucion = make_item(
        "CAUCIÓN COLOCADORA", 300, tipo="CAUCIONESPESOS", tipo_traducido="Caución", variacion=-40.74, disponible=0
    )
    row = build(liquidez=[caucion])["Caución"]

    assert row["variacion"] is None
    assert row["tasa"] == 40.74
    assert row["disponible"] is None


def test_usd_position_keeps_its_price_in_dollars():
    row = build(inversion=[make_item("IOLDOLD", 300, moneda="USD")])["IOLDOLD"]

    assert row["signo_moneda"] == "US$"
    assert row["ganancia_pct"] == 12.5


def test_available_amount_only_when_it_differs_and_unclassified_is_explicit():
    rows = build(inversion=[make_item("A", 1, disponible=4, sector="N/A"), make_item("B", 1)])

    assert rows["A"]["disponible"] == 4
    assert rows["A"]["sector"] == "Sin clasificar"
    assert rows["B"]["disponible"] is None


def test_collected_payments_are_shown_apart_from_the_gain():
    portafolio = {"inversion": [make_item("GD30", 300), make_item("AAPL", 200)]}
    kpis = {"total_patrimonio_modelado": 1000, "cash_disponible_broker": 50}
    rows = build_cartera_rows(portafolio=portafolio, kpis=kpis, cobros={"GD30": 40.0}, cobros_desde=date(2025, 12, 1))
    por_simbolo = {row["simbolo"]: row for row in rows}

    assert (por_simbolo["GD30"]["cobrado"], por_simbolo["GD30"]["ganancia"]) == (40, 100)
    assert por_simbolo["AAPL"]["cobrado"] == 0
    assert "cobrado_desde" not in por_simbolo["Cash"]


def test_empty_portfolio_has_no_rows():
    assert build_cartera_rows(portafolio={}, kpis={}) == []


def test_daily_change_and_caucion_rate_are_visible_without_opening_the_row():
    caucion = make_item("C", 300, tipo="CAUCIONESPESOS", tipo_traducido="Caución", variacion=-35.5, disponible=0)
    rows = list(build(liquidez=[caucion], inversion=[make_item("AAPL", 200)]).values())
    html = render_to_string("dashboard/cartera_detalle.html", {"cartera": rows, "kpis": {}})

    assert html.count("Tasa 35,5%") == 1
    assert "Hoy +1,5" in html

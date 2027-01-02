from datetime import date

import pandas as pd
import pytest

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.ganancias_activos import get_ganancias_desde_inicio
from apps.core.services.patrimonio_reconstruido import get_patrimonio_desde_inicio
from apps.core.tests.test_ganancias_mensuales import HASTA, operacion, posicion, precio
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, MovimientoCaucion

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def historia():
    """Dos mil pesos de aporte, una compra, un dividendo, una caucion y diez dolares. El dolar vale 1000."""
    ImportacionMovimientos.objects.create(desde=date(2026, 1, 1), hasta=HASTA, con_cauciones=True)
    MacroSeriesSnapshot.objects.bulk_create(
        MacroSeriesSnapshot(
            series_key="usdars_mep", source="test", external_id="mep", frequency="D", fecha=dia.date(), value=1000
        )
        for dia in pd.date_range("2025-12-28", HASTA)
    )
    # La inflacion duplica los precios el 1 de abril.
    MacroSeriesSnapshot.objects.bulk_create(
        MacroSeriesSnapshot(
            series_key="uva", source="test", external_id="uva", frequency="D", fecha=dia.date(),
            value=100 if dia < pd.Timestamp(2026, 4, 1) else 200,
        )
        for dia in pd.date_range("2025-12-28", HASTA)
    )  # fmt: skip
    FlujoExterno.objects.create(numero="1", tipo="aporte", fecha=date(2026, 1, 5), moneda="ARS", monto=2000)
    FlujoExterno.objects.create(numero="2", tipo="aporte", fecha=date(2026, 3, 5), moneda="USD", monto=10)
    FlujoExterno.objects.create(numero="3", tipo="retiro", fecha=date(2026, 4, 2), moneda="ARS", monto=100)
    operacion(1, 10, "Compra", "AAA", 1000, 10, gasto=30)
    operacion(2, 10, "Pago de Dividendos", "AAA", 50)
    for tipo, dia, monto in (("colocacion", 3, 500), ("liquidacion", 10, 520)):
        MovimientoCaucion.objects.create(numero="9", tipo=tipo, fecha=date(2026, 2, dia), moneda="ARS", monto=monto)
    for mes, dia, cierre in ((1, 9, 100), (1, 30, 110), (2, 27, 120), (3, 31, 130)):
        precio("AAA", mes, dia, cierre)
    posicion("AAA", 10, 1400)


def _fotos(valor=12340.0, dia=HASTA):
    return pd.Series({pd.Timestamp(dia): valor})


def test_month_ends_add_titles_at_market_price_and_cash():
    resultado = get_patrimonio_desde_inicio(_fotos())

    assert resultado["fechas"] == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-15"]
    assert resultado["pesos"]["patrimonio"] == pytest.approx([2070, 2240, 12340, 12340])
    assert resultado["dolares"]["patrimonio"] == pytest.approx([2.07, 2.24, 12.34, 12.34])
    assert resultado["calculado"] == [True, True, True, False]
    assert resultado["primera_foto"] == HASTA


def test_a_saved_day_replaces_the_calculated_one():
    resultado = get_patrimonio_desde_inicio(pd.concat([_fotos(2500.0, date(2026, 2, 28)), _fotos()]))

    assert resultado["pesos"]["patrimonio"][1] == 2500
    assert resultado["calculado"] == [True, False, True, False]


def test_nothing_is_shown_when_movements_do_not_explain_the_last_saved_day():
    assert get_patrimonio_desde_inicio(_fotos(20000.0)) is None


def test_nothing_is_shown_without_imported_movements():
    ImportacionMovimientos.objects.all().delete()

    assert get_patrimonio_desde_inicio(_fotos()) is None
    assert get_patrimonio_desde_inicio(pd.Series(dtype=float)) is None


def test_months_after_the_last_import_are_not_calculated():
    ImportacionMovimientos.objects.update(hasta=date(2026, 3, 10))
    posicion("AAA", 10, 1200, mes=3, dia=5)

    resultado = get_patrimonio_desde_inicio(pd.concat([_fotos(12240.0, date(2026, 3, 5)), _fotos()]))

    assert resultado["fechas"] == ["2026-01-31", "2026-02-28", "2026-03-05", "2026-04-15"]


def test_contributions_minus_withdrawals_are_measured_at_the_value_of_each_day():
    resultado = get_patrimonio_desde_inicio(_fotos())

    assert resultado["pesos"]["ingresado"] == pytest.approx([2000, 2000, 12000, 11900])
    assert resultado["dolares"]["ingresado"] == pytest.approx([2, 2, 12, 11.9])
    assert resultado["pesos_de_hoy"]["ingresado"] == pytest.approx([4000, 4000, 24000, 23900])
    assert resultado["pesos_de_hoy"]["patrimonio"] == pytest.approx([4140, 4480, 24680, 12340])


def test_today_gain_is_the_same_as_in_evolucion():
    resultado = get_patrimonio_desde_inicio(_fotos())
    total = get_ganancias_desde_inicio(HASTA)["medir_total"](12340.0)

    for unidad, clave in (("pesos", "ganancia"), ("dolares", "ganancia_dolares"), ("pesos_de_hoy", "ganancia_real")):
        medido = resultado[unidad]
        assert medido["patrimonio"][-1] - medido["ingresado"][-1] == pytest.approx(total[clave], abs=0.01)


def test_contributions_stop_at_the_first_one_that_cannot_be_valued():
    FlujoExterno.objects.create(
        numero="4", tipo="titulos_recibidos", fecha=date(2026, 3, 10), moneda="ARS", simbolo="ZZZ", cantidad=1
    )

    ingresado = get_patrimonio_desde_inicio(_fotos())["pesos"]["ingresado"]

    assert ingresado[:2] == [2000, 2000] and ingresado[2:] == [None, None]

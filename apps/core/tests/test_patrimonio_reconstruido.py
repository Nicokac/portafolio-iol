from datetime import date

import pandas as pd
import pytest

from apps.core.models import MacroSeriesSnapshot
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
    assert resultado["pesos"] == pytest.approx([2070, 2240, 12340, 12340])
    assert resultado["dolares"] == pytest.approx([2.07, 2.24, 12.34, 12.34])
    assert resultado["calculado"] == [True, True, True, False]
    assert resultado["primera_foto"] == HASTA


def test_a_saved_day_replaces_the_calculated_one():
    resultado = get_patrimonio_desde_inicio(pd.concat([_fotos(2500.0, date(2026, 2, 28)), _fotos()]))

    assert resultado["pesos"][1] == 2500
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

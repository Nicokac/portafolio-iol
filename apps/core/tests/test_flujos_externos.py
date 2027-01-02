from datetime import date, datetime

import pandas as pd
import pytest
from django.utils import timezone

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.flujos_externos import get_cobertura, get_flujos, get_intereses_caucion
from apps.core.services.patrimonio_history import daily_returns
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, MovimientoCaucion, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

pytestmark = pytest.mark.django_db


def flujo(numero, tipo, dia, **campos):
    return FlujoExterno.objects.create(numero=numero, tipo=tipo, fecha=date(2026, 3, dia), **{"moneda": "ARS", **campos})


def test_flows_are_signed_and_valued_in_pesos():
    MacroSeriesSnapshot.objects.create(
        series_key="usdars_oficial", source="test", external_id="1", frequency="D", fecha=date(2026, 3, 6), value=1000
    )
    ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=timezone.make_aware(datetime(2026, 3, 20, 12)), pais_consulta="argentina", simbolo="GD30",
        descripcion="", cantidad=100, comprometido=0, disponible_inmediato=0, puntos_variacion=0, variacion_diaria=0,
        ultimo_precio=90000, ppc=0, ganancia_porcentaje=0, ganancia_dinero=0, valorizado=90000, pais_titulo="argentina",
        mercado="bcba", tipo="TitulosPublicos", moneda="peso_Argentino",
    )  # fmt: skip
    flujo("0", "aporte", 1, monto=999)  # El dia inicial ya esta dentro del patrimonio.
    flujo("1", "aporte", 2, monto=500)
    flujo("2", "retiro", 9, monto=10, moneda="USD")
    flujo("3", "titulos_recibidos", 10, simbolo="GD30", cantidad=5)
    flujo("4", "titulos_recibidos", 11, simbolo="OTRO", cantidad=5)
    flujo("5", "aporte", 30, monto=1, moneda="USD")  # Sin dolar cercano.

    flujos = get_flujos(date(2026, 3, 1), date(2026, 3, 31))

    assert [item["monto"] for item in flujos] == [500, -10000, 4500, None, None]


def test_transferred_titles_use_the_closest_price_known():
    OperacionIOL.objects.create(
        numero="9", fecha_orden=timezone.make_aware(datetime(2026, 3, 8)), mercado="BCBA", modalidad="",
        fecha_operada=timezone.make_aware(datetime(2026, 3, 8)), tipo="Compra", estado="terminada", simbolo="AAA",
        moneda="peso_Argentino", cantidad_operada=2, monto_operado=300,
    )  # fmt: skip
    flujo("1", "titulos_recibidos", 10, simbolo="AAA", cantidad=4)

    assert [item["monto"] for item in get_flujos(date(2026, 3, 1), date(2026, 3, 31))] == [600]


def test_caucion_interest_is_what_came_back_minus_what_was_lent():
    for numero, tipo, dia, monto in [
        ("1", "colocacion", 1, 1000), ("1", "liquidacion", 5, 1010), ("2", "colocacion", 6, 1010),
        ("3", "colocacion", 1, 50), ("3", "liquidacion", 2, 51),
    ]:  # fmt: skip
        MovimientoCaucion.objects.create(
            numero=numero, tipo=tipo, fecha=date(2026, 3, dia), moneda="ARS", monto=monto
        )
    ImportacionMovimientos.objects.create(desde="2026-03-01", hasta="2026-03-31")
    assert get_intereses_caucion(date(2026, 3, 2), date(2026, 3, 31)) is None

    ImportacionMovimientos.objects.create(desde="2026-03-01", hasta="2026-03-31", con_cauciones=True)
    assert get_intereses_caucion(date(2026, 3, 2), date(2026, 3, 31)) == 10
    assert get_intereses_caucion(date(2026, 2, 10), date(2026, 3, 31)) is None


def test_a_deposit_is_not_a_daily_gain():
    flujo("1", "aporte", 10, monto=500)
    serie = pd.Series([1000.0, 1000.0, 1530.0], index=pd.to_datetime(["2026-03-08", "2026-03-09", "2026-03-10"]))

    assert list(daily_returns(serie)) == pytest.approx([0, 0.03])


def test_coverage_joins_consecutive_imports_and_stops_at_gaps():
    assert get_cobertura() is None
    for desde, hasta in [("2026-01-01", "2026-01-31"), ("2026-03-01", "2026-03-31"), ("2026-04-01", "2026-04-15")]:
        ImportacionMovimientos.objects.create(desde=desde, hasta=hasta)

    assert get_cobertura() == (date(2026, 3, 1), date(2026, 4, 15))

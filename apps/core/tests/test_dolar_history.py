from datetime import date, timedelta

import pytest

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.dolar_history import get_dolar

pytestmark = pytest.mark.django_db
DESDE, HASTA = date(2026, 3, 1), date(2026, 3, 31)


def cargar(clave, dias, valor):
    for dia in dias:
        MacroSeriesSnapshot.objects.create(
            series_key=clave, source="x", external_id=clave, frequency="daily", fecha=DESDE + timedelta(days=dia), value=valor
        )


def test_uses_mep_when_it_covers_the_period():
    cargar("usdars_oficial", range(0, 31, 5), 1000)
    cargar("usdars_mep", range(-2, 31, 6), 1200)

    dolar = get_dolar(DESDE, HASTA)

    assert dolar["nombre"] == "MEP"
    assert set(dolar["serie"]) == {1200}


@pytest.mark.parametrize("dias_mep", [[], range(5, 31), [0, 1, 20, 30], range(0, 20)])
def test_uses_official_when_mep_has_holes(dias_mep):
    cargar("usdars_oficial", range(0, 31, 5), 1000)
    cargar("usdars_mep", dias_mep, 1200)

    assert get_dolar(DESDE, HASTA)["nombre"] == "oficial"

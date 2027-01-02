from datetime import date, datetime
from decimal import Decimal
from itertools import count

import pytest
from django.utils import timezone

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.ganancias_activos import (
    get_cobros,
    get_ganancias,
    get_ganancias_desde_inicio,
    medir_ganancia_en_pesos,
)
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

pytestmark = pytest.mark.django_db

INICIO, FIN = date(2026, 3, 2), date(2026, 3, 30)
_numeros = count(1)


def momento(dia, hora=12):
    return timezone.make_aware(datetime(2026, 3, dia, hora))


def posicion(dia, simbolo, cantidad, valor, *, moneda="peso_Argentino", tipo="CEDEARS", ganancia=0):
    return ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=momento(dia), pais_consulta="argentina", simbolo=simbolo, descripcion=simbolo,
        cantidad=cantidad, comprometido=0, disponible_inmediato=0, puntos_variacion=0, variacion_diaria=0,
        ultimo_precio=1, ppc=1, ganancia_porcentaje=5, ganancia_dinero=ganancia, valorizado=valor,
        pais_titulo="argentina", mercado="bcba", tipo=tipo, moneda=moneda,
    )  # fmt: skip


def operacion(dia, tipo, simbolo, monto, cantidad=None, *, moneda="peso_Argentino", mercado="BCBA", hora=15, **campos):
    return OperacionIOL.objects.create(
        numero=str(next(_numeros)), fecha_orden=momento(dia, hora), fecha_operada=momento(dia, hora), tipo=tipo,
        estado="terminada", mercado=mercado, simbolo=simbolo, moneda=moneda, modalidad="", cantidad_operada=cantidad,
        monto_operado=monto, **campos,
    )  # fmt: skip


def dolar(dia, valor):
    for serie in ("usdars_mep", "usdars_oficial"):
        MacroSeriesSnapshot.objects.create(
            series_key=serie, source="test", external_id=serie, frequency="D", fecha=date(2026, 3, dia), value=valor
        )


def medir():
    resultado = get_ganancias(INICIO, FIN)
    return {fila["simbolo"]: fila for fila in resultado["activos"]}, resultado


def test_a_purchase_is_not_a_gain_and_a_maturity_is_not_a_loss():
    posicion(2, "AAA", 10, 1000)
    posicion(2, "BONO", 100, 500, tipo="TitulosPublicos")
    posicion(2, "CAUCIÓN COLOCADORA", 1, 9000, tipo="CAUCIONESPESOS")
    posicion(30, "AAA", 30, 2900)
    operacion(2, "Compra", "AAA", 50, 1, hora=9)  # Anterior a la foto: ya esta en la posicion.
    operacion(10, "Compra", "AAA", 2000, 20)
    operacion(20, "Pago de Amortización", "BONO", 560)
    operacion(20, "Pago de Amortización", "BONO", None)

    filas, resultado = medir()

    assert filas["AAA"]["ganancia"] == pytest.approx(-100)
    assert filas["AAA"]["pct"] == pytest.approx(-100 / 3000 * 100)
    assert (filas["BONO"]["ganancia"], filas["BONO"]["estado"]) == (60, "Vencido")
    assert set(filas) == {"AAA", "BONO"}
    assert resultado["sin_explicar"] == []


def test_dollar_payments_use_that_day_rate_even_when_iol_omits_the_currency():
    dolar(2, 1000)
    dolar(8, 1200)
    posicion(2, "AAA", 10, 1000)
    posicion(30, "AAA", 10, 1000)
    operacion(9, "Pago de Dividendos", "AAA US$", 2, moneda="")
    operacion(9, "Pago de Dividendos", "AAA", None)

    filas, _ = medir()

    assert filas["AAA"]["cobros"] == 2400
    assert get_cobros(INICIO, FIN) == {"AAA": 2400}
    assert get_cobros(INICIO, date(2026, 3, 8)) == {}


def test_buying_a_bond_to_sell_it_in_dollars_is_not_an_investment_in_the_bond():
    dolar(2, 1000)
    dolar(10, 1000)
    posicion(2, "AL30", 50, 500, tipo="TitulosPublicos")
    posicion(30, "AL30", 60, 660, tipo="TitulosPublicos")
    operacion(10, "Compra", "AL30", 1100, 110)
    operacion(10, "Venta", "AL30D", 0.9, 100, moneda="dolar_Estadounidense")

    filas, resultado = medir()

    assert (filas["AL30"]["compras"], filas["AL30"]["ventas"]) == (pytest.approx(100), pytest.approx(0))
    assert filas["AL30"]["ganancia"] == pytest.approx(60)
    assert resultado["compras_de_dolares"] == ["AL30"]
    assert resultado["sin_explicar"] == []


def test_fees_reduce_the_gain_of_each_asset():
    dolar(2, 1000)
    dolar(10, 1000)
    posicion(2, "AAA", 10, 1000)
    posicion(30, "AAA", 15, 1500)
    posicion(30, "SINDATO", 1, 100)
    operacion(10, "Compra", "AAA", 1000, 10, aranceles_ars=12, aranceles_usd=0)
    operacion(11, "Venta", "AAA", 500, 5, aranceles_ars=5, aranceles_usd=0.001)
    operacion(12, "Pago de Dividendos", "AAA US$", 0.02, moneda="dolar_Estadounidense")
    operacion(12, "Pago de Dividendos", "AAA", None, aranceles_ars=3, aranceles_usd=0)
    operacion(12, "Compra", "SINDATO", 100, 1)
    operacion(12, "Suscripción FCI", "FONDO", 100, 1)

    filas, resultado = medir()

    assert filas["AAA"]["gastos"] == pytest.approx(12 + 5 + 1 + 3)
    assert (filas["AAA"]["compras"], filas["AAA"]["ventas"], filas["AAA"]["cobros"]) == (1000, 500, 20)
    assert filas["AAA"]["ganancia"] == pytest.approx(20 - 21)
    # Solo se avisa por la compra: los fondos no cobran comision.
    assert resultado["sin_gastos"] == 1
    assert get_cobros(INICIO, FIN) == {"AAA": 20}


def test_the_cost_of_buying_dollars_is_not_charged_to_the_bond():
    dolar(2, 1000)
    dolar(10, 1000)
    posicion(2, "AL30", 50, 500, tipo="TitulosPublicos")
    posicion(30, "AL30", 75, 750, tipo="TitulosPublicos")
    operacion(10, "Compra", "AL30", 1000, 100, aranceles_ars=40, aranceles_usd=0)
    operacion(10, "Venta", "AL30D", 0.7, 75, moneda="dolar_Estadounidense", aranceles_ars=0, aranceles_usd=0.01)

    filas, _ = medir()

    assert filas["AL30"]["compras"] == pytest.approx(250)
    assert filas["AL30"]["gastos"] == pytest.approx(10)
    assert filas["AL30"]["ganancia"] == pytest.approx(-10)


def test_splits_are_explained_but_missing_operations_are_reported():
    posicion(2, "SPLIT", 22, 2200)
    posicion(2, "FALTA", 10, 1000)
    posicion(2, "RECIBE", 10, 1000)
    posicion(30, "SPLIT", 78, 2600)
    posicion(30, "FALTA", 12, 1200)
    posicion(30, "RECIBE", 15, 1500)
    operacion(5, "Compra", "SPLIT", 300, 3)
    operacion(20, "Compra", "SPLIT", 100, 3)
    FlujoExterno.objects.create(
        numero="1", tipo="titulos_recibidos", fecha=date(2026, 3, 10), moneda="ARS", simbolo="RECIBE", cantidad=5
    )

    filas, resultado = medir()

    assert filas["RECIBE"]["ganancia"] == pytest.approx(0)
    assert resultado["sin_explicar"] == ["FALTA"]


def test_titles_received_as_a_payment_explain_the_holding_without_changing_the_gain():
    posicion(2, "BONO", 500, 5000)
    posicion(30, "BONO", 501, 5010)
    posicion(2, "SPLIT", 4, 400)
    posicion(30, "SPLIT", 12, 480)
    # La cartera ya mostraba el split cuando IOL lo anoto.
    posicion(2, "TARDE", 12, 480)
    posicion(30, "TARDE", 12, 480)
    operacion(10, "Pago de Dividendos", "SPLIT", None, 8)
    operacion(10, "Pago de Dividendos", "TARDE", None, 8)
    assert medir()[1]["sin_explicar"] == ["BONO"]

    operacion(10, "Pago de Dividendos", "BONO", None, 1)
    filas, resultado = medir()

    assert resultado["sin_explicar"] == []
    assert (filas["BONO"]["ganancia"], filas["SPLIT"]["ganancia"]) == pytest.approx((10, 80))

    # Con plata, la cantidad es la tenencia que genero el pago: no entran titulos.
    operacion(12, "Pago de Renta", "BONO", 30, 501)
    filas, resultado = medir()
    assert (filas["BONO"]["cobros"], resultado["sin_explicar"]) == (30, [])


def test_us_account_is_reported_apart_and_missing_rates_are_flagged():
    posicion(2, "AAA", 10, 1000)
    posicion(30, "AAA", 10, 1000)
    operacion(5, "Compra", "TTWO", 200, 1, moneda="dolar_Estadounidense", mercado="NASDAQ")
    assert get_ganancias(INICIO, FIN)["sin_valuar"] == ["TTWO"]

    dolar(2, 1000)
    dolar(5, 1000)
    filas, resultado = medir()

    assert set(filas) == {"AAA"}
    assert resultado["eeuu"]["compras"] == 200000
    assert resultado["sin_valuar"] == []


def importar(desde="2026-03-01"):
    ImportacionMovimientos.objects.create(desde=desde, hasta="2026-03-31")


def uva(dia, valor):
    MacroSeriesSnapshot.objects.create(
        series_key="uva", source="test", external_id="uva", frequency="D", fecha=date(2026, 3, dia), value=valor
    )


def test_since_the_start_measures_pesos_dollars_and_inflation():
    for dia, valor in ((3, 1000), (10, 1250), (17, 1250), (24, 2000), (30, 2000)):
        dolar(dia, valor)
    for dia, valor in ((3, 100), (10, 100), (30, 200)):
        uva(dia, valor)
    posicion(30, "AAA", 20, 4000)
    operacion(3, "Compra", "AAA", 1000, 10)
    operacion(10, "Compra", "AAA", 1250, 10)
    FlujoExterno.objects.create(numero="1", tipo="aporte", fecha=date(2026, 3, 2), moneda="ARS", monto=1)
    FlujoExterno.objects.create(numero="2", tipo="aporte", fecha=date(2026, 3, 3), moneda="ARS", monto=2250)
    importar()

    resultado = get_ganancias_desde_inicio(FIN)
    (fila,) = resultado["activos"]

    assert resultado["desde"] == date(2026, 3, 2)
    assert fila["ganancia"] == 1750
    assert fila["ganancia_dolares"] == pytest.approx(0)
    assert fila["ganancia_real"] == pytest.approx(4000 - 4500)
    total = resultado["medir_total"](4000)
    assert total["ganancia"] == 1749
    assert total["ganancia_dolares"] is None  # El 2 todavia no habia dolar.


def test_since_the_start_needs_the_whole_history():
    dolar(3, 1000)
    posicion(30, "AAA", 20, 4000)
    operacion(5, "Compra", "AAA", 1000, 7)
    assert get_ganancias_desde_inicio(FIN) is None
    importar("2026-03-08")
    assert get_ganancias_desde_inicio(FIN) is None
    importar("2026-03-01")
    assert get_ganancias_desde_inicio(FIN) is None  # Faltan 13: no se sabe cuanto costo.

    operacion(6, "Compra", "AAA", 900, 12.5)
    assert get_ganancias_desde_inicio(FIN)["sin_explicar"] == ["AAA"]


def test_a_maturity_without_its_purchase_is_reported():
    posicion(2, "AAA", 10, 1000)
    posicion(30, "AAA", 10, 1000)
    operacion(20, "Pago de Amortización", "LETRA", 560)

    assert get_ganancias(INICIO, FIN)["sin_explicar"] == ["LETRA"]


def test_both_days_need_saved_positions():
    posicion(2, "AAA", 10, 1000)

    assert get_ganancias(INICIO, FIN) is None
    assert get_ganancias(INICIO, INICIO) is None


def test_dollar_fund_gain_includes_what_the_dollar_rose():
    dolar(2, 1000)
    dolar(9, 1100)
    # Ya convertida: 15 dolares a 1200.
    fondo = posicion(30, "FONDO", 15, Decimal("18000"), moneda="dolar_Estadounidense", ganancia=0)
    operacion(3, "Suscripción FCI", "FONDO", 10, 10, moneda="")
    operacion(9, "Suscripción FCI", "FONDO", 10, 10, moneda="dolar_Estadounidense")
    operacion(10, "Rescate FCI", "FONDO", 5, 5, moneda="dolar_Estadounidense")

    medir_ganancia_en_pesos([fondo])

    # Costaron 21000 las 20 cuotas; quedan 15.
    assert float(fondo.ganancia_dinero) == pytest.approx(18000 - 15750)
    assert fondo.ganancia_porcentaje_usd == 5


def test_dollar_fund_keeps_iol_gain_when_operations_are_missing():
    dolar(2, 1000)
    fondo = posicion(30, "FONDO", 15, Decimal("18000"), moneda="dolar_Estadounidense", ganancia=Decimal("700"))
    operacion(3, "Suscripción FCI", "FONDO", 10, 10, moneda="dolar_Estadounidense")

    medir_ganancia_en_pesos([fondo])

    assert fondo.ganancia_dinero == 700
    assert not hasattr(fondo, "ganancia_porcentaje_usd")

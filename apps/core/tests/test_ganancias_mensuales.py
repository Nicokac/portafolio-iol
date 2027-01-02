from datetime import date, datetime
from decimal import Decimal
from itertools import count
from unittest.mock import Mock

import pandas as pd
import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.core.models import IOLHistoricalPriceSnapshot, MacroSeriesSnapshot
from apps.core.services.ganancias_activos import get_ganancias_desde_inicio
from apps.core.services.ganancias_mensuales import UNIDADES, get_ganancias_mensuales, get_precios_necesarios
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.operaciones_iol.models import ImportacionMovimientos, MovimientoCaucion, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

pytestmark = pytest.mark.django_db

HASTA = date(2026, 4, 15)
_numeros = count(1)


@pytest.fixture(autouse=True)
def historia():
    """Movimientos desde enero; el dolar sube de 1000 a 1200 y la inflacion duplica la UVA."""
    ImportacionMovimientos.objects.create(desde=date(2026, 1, 1), hasta=HASTA, con_cauciones=True)
    dias = pd.date_range("2025-12-28", HASTA)
    for serie, desde, hasta in (("usdars_mep", 1000, 1200), ("uva", 100, 200)):
        MacroSeriesSnapshot.objects.bulk_create(
            MacroSeriesSnapshot(
                series_key=serie, source="test", external_id=serie, frequency="D", fecha=dia.date(),
                value=Decimal(str(round(desde + (hasta - desde) * i / (len(dias) - 1), 4))),
            )
            for i, dia in enumerate(dias)
        )  # fmt: skip


def momento(mes, dia, hora=15):
    return timezone.make_aware(datetime(2026, mes, dia, hora))


def posicion(simbolo, cantidad, valor, *, mes=4, dia=15, tipo="CEDEARS", moneda="peso_Argentino"):
    ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=momento(mes, dia, 18), pais_consulta="argentina", simbolo=simbolo, descripcion=simbolo,
        cantidad=cantidad, comprometido=0, disponible_inmediato=0, puntos_variacion=0, variacion_diaria=0,
        ultimo_precio=1, ppc=1, ganancia_porcentaje=0, ganancia_dinero=0, valorizado=valor,
        pais_titulo="argentina", mercado="bcba", tipo=tipo, moneda=moneda,
    )  # fmt: skip


def operacion(mes, dia, tipo, simbolo, monto, cantidad=None, *, mercado="BCBA", gasto=None):
    OperacionIOL.objects.create(
        numero=str(next(_numeros)), fecha_orden=momento(mes, dia), fecha_operada=momento(mes, dia), tipo=tipo,
        estado="terminada", mercado=mercado, simbolo=simbolo, modalidad="", cantidad_operada=cantidad,
        moneda="peso_Argentino" if mercado == "BCBA" else "dolar_Estadounidense", monto_operado=monto,
        aranceles_ars=gasto,
    )  # fmt: skip


def precio(simbolo, mes, dia, cierre, source="yfinance", mercado="bcba"):
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo=simbolo, mercado=mercado, source=source, fecha=date(2026, mes, dia), close=cierre
    )


def medir(simbolo, unidad="ganancia"):
    """Ganancia del activo en cada mes. De paso, los meses tienen que sumar lo mismo que "Desde el principio"."""
    meses = get_ganancias_mensuales(HASTA)
    por_mes = [sum(fila[unidad] for fila in mes["activos"] if fila["simbolo"] == simbolo) for mes in meses]
    inicio = get_ganancias_desde_inicio(HASTA)
    filas = {fila["simbolo"]: fila for fila in [*inicio["activos"], inicio["eeuu"]] if fila}
    for clave in UNIDADES:
        suma = sum(fila[clave] for mes in meses for fila in mes["activos"] if fila["simbolo"] == simbolo)
        assert suma == pytest.approx(filas[simbolo][clave], abs=0.01)
    return por_mes, meses


def test_each_month_counts_price_changes_and_payments_but_not_purchases():
    operacion(1, 10, "Compra", "AAA", 1000, 10)
    operacion(2, 10, "Compra", "AAA", 1200, 10)
    operacion(3, 10, "Pago de Dividendos", "AAA", 50)
    for mes, dia, cierre in ((1, 9, 100), (1, 30, 110), (2, 10, 120), (2, 27, 130), (3, 31, 120)):
        precio("AAA", mes, dia, cierre)
    posicion("AAA", 20, 2500)

    por_mes, meses = medir("AAA")

    assert por_mes == pytest.approx([100, 300, -150, 100])
    assert [mes["hasta"] for mes in meses][-2:] == [date(2026, 3, 31), HASTA]
    assert not any(mes["estimado_al_final"] for mes in meses)


def test_fees_count_in_the_month_they_were_paid_and_do_not_change_prices():
    operacion(1, 10, "Compra", "AAA", 1000, 10, gasto=30)
    operacion(3, 5, "Pago de Dividendos", "AAA", None, gasto=7)
    posicion("AAA", 10, 1000)
    for mes, dia in ((1, 10), (1, 30), (2, 27), (3, 31)):
        precio("AAA", mes, dia, 100)

    ganancias, _ = medir("AAA")

    assert ganancias == pytest.approx([-30, 0, -7, 0])


def test_without_prices_the_month_is_estimated_and_a_matured_bill_leaves_the_portfolio():
    operacion(1, 10, "Compra", "S31M6", 1000, 1000)
    operacion(3, 20, "Pago de Amortización", "S31M6", 1210)
    posicion("AAA", 1, 1)
    operacion(4, 14, "Compra", "AAA", 1, 1)

    por_mes, meses = medir("S31M6")

    assert sum(por_mes) == pytest.approx(210)
    assert all(ganancia > 0 for ganancia in por_mes[:3]) and por_mes[3] == 0
    assert [mes["estimado_al_final"] for mes in meses] == [True, True, False, False]


@pytest.mark.parametrize("corregidos", [True, False])
def test_a_split_is_not_a_gain_whether_or_not_the_source_adjusts_old_prices(corregidos):
    operacion(1, 10, "Compra", "NVDA", 1000, 1)
    operacion(3, 20, "Compra", "NVDA", 300, 3)
    viejo = 1 if corregidos else 10
    for mes, dia, cierre in ((1, 9, 100 * viejo), (1, 30, 100 * viejo), (2, 27, 100 * viejo), (3, 2, 100), (3, 31, 100)):
        precio("NVDA", mes, dia, cierre)
    posicion("NVDA", 13, 1430)

    por_mes, _ = medir("NVDA")

    assert por_mes == pytest.approx([0, 0, 0, 130])


def test_a_reported_split_uses_its_own_date_and_titles_as_dividend_enter_that_month():
    """Dos splits y un dividendo en titulos: la cantidad final sola no alcanza para deducirlos."""
    operacion(1, 10, "Compra", "AAA", 1200, 2)
    operacion(2, 10, "Pago de Dividendos", "AAA", None, 2)
    operacion(3, 10, "Pago de Dividendos", "AAA", None, 8)
    operacion(3, 20, "Compra", "AAA", 800, 8)
    operacion(4, 10, "Pago de Dividendos", "AAA", None, 1)
    for mes, dia, cierre in ((1, 9, 100), (1, 30, 100), (2, 27, 110), (3, 31, 110)):
        precio("AAA", mes, dia, cierre)
    posicion("AAA", 21, 2310)

    por_mes, _ = medir("AAA")

    assert por_mes == pytest.approx([0, 120, 80, 110])


def test_bond_prices_are_quoted_per_hundred_and_unrelated_prices_are_ignored():
    operacion(1, 10, "Compra", "AL30", 900, 1000)
    operacion(1, 10, "Compra", "RARO", 1000, 10)
    for mes, dia, cierre in ((1, 9, 90), (1, 30, 95), (2, 27, 100), (3, 31, 100)):
        precio("AL30", mes, dia, cierre, source="iol")
        precio("RARO", mes, dia, cierre / 20)
    posicion("AL30", 1000, 1100, tipo="TitulosPublicos")
    posicion("RARO", 10, 1000)

    assert medir("AL30")[0] == pytest.approx([50, 50, 0, 100])
    assert medir("RARO")[0] == pytest.approx([0, 0, 0, 0])


def test_dollar_funds_and_us_titles_follow_the_dollar(monkeypatch):
    monkeypatch.setattr("apps.core.services.ganancias_mensuales.get_titulos_eeuu_ars", lambda dia: 24000)
    monkeypatch.setattr("apps.core.services.ganancias_activos.get_titulos_eeuu_ars", lambda dia: 24000)
    operacion(1, 10, "Compra", "TTWO", 20, 1, mercado="NASDAQ")
    operacion(1, 10, "Compra", "AAA", 1, 1)
    posicion("AAA", 1, 1)
    for mes, dia in ((1, 30), (2, 27), (3, 31)):
        precio("TTWO", mes, dia, 20, mercado="NASDAQ")

    pesos, _ = medir("EE.UU.")
    dolares, _ = medir("EE.UU.", "ganancia_dolares")

    assert all(ganancia > 0 for ganancia in pesos)
    assert dolares == pytest.approx([0, 0, 0, 0], abs=0.01)


def test_caution_interest_falls_short_when_inflation_was_higher():
    operacion(1, 10, "Compra", "AAA", 1, 1)
    posicion("AAA", 1, 1)
    for tipo, dia, monto in (("COLOCACION", 2, 1000), ("LIQUIDACION", 27, 1010)):
        MovimientoCaucion.objects.create(
            tipo=getattr(MovimientoCaucion.Tipo, tipo), numero="1", fecha=date(2026, 2, dia), monto=monto, moneda="ARS"
        )

    caucion = [mes["caucion"] for mes in get_ganancias_mensuales(HASTA)]

    assert [item["ganancia"] for item in caucion] == [0, 10, 0, 0]
    assert caucion[1]["ganancia_real"] < 0 and caucion[1]["ganancia_dolares"] < 0


def test_missing_inflation_data_leaves_only_that_unit_empty():
    MacroSeriesSnapshot.objects.filter(series_key="uva").delete()
    operacion(1, 10, "Compra", "AAA", 1000, 10)
    posicion("AAA", 10, 1100)

    enero = get_ganancias_mensuales(HASTA)[0]

    assert enero["ganancia_real"] is None
    assert enero["ganancia"] is not None and enero["ganancia_dolares"] is not None


def test_prices_are_requested_from_the_first_purchase_until_the_title_was_sold():
    operacion(1, 10, "Compra", "AAA", 1000, 10)
    operacion(1, 12, "Compra", "COIN", 1000, 10)
    operacion(2, 12, "Venta", "COIN", 1000, 10)
    operacion(3, 2, "Compra", "TTWO", 20, 1, mercado="NASDAQ")
    posicion("AAA", 10, 1100)

    pedidos = {item["simbolo"]: item for item in get_precios_necesarios(HASTA)}

    assert (pedidos["AAA"]["desde"], pedidos["AAA"]["hasta"]) == (date(2026, 1, 10), HASTA)
    assert (pedidos["COIN"]["hasta"], pedidos["COIN"]["mercado"]) == (date(2026, 2, 12), "bcba")
    assert (pedidos["TTWO"]["mercado"], pedidos["TTWO"]["hasta"]) == ("NASDAQ", HASTA)


def _pedido(simbolo, tipo, desde=date(2026, 1, 1)):
    return {"simbolo": simbolo, "mercado": "bcba", "tipo": tipo, "desde": desde, "hasta": HASTA}


def test_download_asks_iol_when_yahoo_is_short_and_never_repeats_what_is_saved():
    cliente = Mock()
    cliente.get_titulo_historicos.side_effect = lambda mercado, simbolo, params: [
        {"fecha": dia.date().isoformat(), "ultimoPrecio": 100, "cierre": 100}
        for dia in pd.bdate_range(params["desde"], params["hasta"])
    ]
    servicio = IOLHistoricalPriceService(client=cliente)
    servicio._get_yfinance_historical_rows = Mock(return_value=[{"fecha": HASTA, "close": 5}])
    pedidos = [
        _pedido("DISN", "CEDEARS"),
        _pedido("AL30", "TitulosPublicos", date(2024, 1, 1)),
        _pedido("FONDO", "FondoComundeInversion"),
    ]

    primera = [item["estado"] for item in servicio.sync_precios_de_periodos(pedidos)]
    llamadas = cliente.get_titulo_historicos.call_count
    segunda = [item["estado"] for item in servicio.sync_precios_de_periodos(pedidos)]

    assert primera == segunda == ["completo", "completo", "sin_precios"]
    assert llamadas == 4  # Uno de DISN y AL30 de a un anio.
    assert cliente.get_titulo_historicos.call_count == llamadas


def test_saved_prices_that_stop_early_are_completed():
    servicio = IOLHistoricalPriceService(client=Mock())
    for dia in pd.bdate_range("2026-01-01", "2026-04-02"):
        precio("AAA", dia.month, dia.day, 100)

    assert not servicio._esta_cubierto(_pedido("AAA", "CEDEARS"))
    precio("AAA", 4, 14, 100)
    assert servicio._esta_cubierto(_pedido("AAA", "CEDEARS"))


def test_old_prices_do_not_hide_that_the_last_year_is_missing():
    """Precios de hace anios no alcanzan para medir el riesgo: hay que seguir pidiendo los nuevos."""
    posicion("DISN", 1, 100)
    for dia in pd.bdate_range("2023-01-02", "2023-06-30"):
        IOLHistoricalPriceSnapshot.objects.create(
            simbolo="DISN", mercado="bcba", source="yfinance", fecha=dia.date(), close=100
        )

    (estado,) = IOLHistoricalPriceService(client=Mock()).get_estado_precios()

    assert estado["ultima_yahoo"] is None and not estado["suficientes"]


def test_daily_update_includes_titles_held_in_the_us_account(monkeypatch):
    from apps.core.services import actualizacion_service

    hoy = timezone.localdate()
    pedidos = [
        {"simbolo": "TTWO", "mercado": "NASDAQ", "hasta": hoy},
        {"simbolo": "SPCX", "mercado": "NASDAQ", "hasta": date(2026, 2, 1)},
        {"simbolo": "AAA", "mercado": "bcba", "hasta": hoy},
    ]
    servicio = Mock()
    servicio.sync_precios_activos.return_value = {}
    servicio.sync_precios_de_periodos.side_effect = lambda items: [
        {"simbolo": item["simbolo"], "estado": "fallo", "detalle": "sin datos"} for item in items
    ]
    monkeypatch.setattr(actualizacion_service, "get_precios_necesarios", lambda dia: pedidos)
    monkeypatch.setattr(actualizacion_service, "IOLHistoricalPriceService", lambda: servicio)

    assert actualizacion_service._actualizar_precios_activos() == {"TTWO": "sin datos"}


def test_one_failed_download_does_not_stop_the_others():
    cliente = Mock(last_error={"message": "IOL no responde"})
    cliente.get_titulo_historicos.side_effect = [RuntimeError, None]
    servicio = IOLHistoricalPriceService(client=cliente)

    estados = list(servicio.sync_precios_de_periodos([_pedido("AL30", ""), _pedido("GD30", "")]))

    assert [item["estado"] for item in estados] == ["fallo", "fallo"]
    assert estados[1]["detalle"] == "IOL no responde"


def test_command_needs_the_movements_since_the_start():
    with pytest.raises(SystemExit, match="Importar movimientos"):
        call_command("sync_iol_historical_prices", "--desde-inicio")


def test_command_reports_each_title(capsys, monkeypatch):
    operacion(1, 10, "Compra", "AAA", 1000, 10)
    posicion("AAA", 10, 1100)
    monkeypatch.setattr(
        IOLHistoricalPriceService, "sync_precios_de_periodos",
        lambda self, pedidos: [{"simbolo": item["simbolo"], "estado": "parcial", "detalle": "3 precios"} for item in pedidos],
    )  # fmt: skip

    call_command("sync_iol_historical_prices", "--desde-inicio")

    assert "AAA: parcial (3 precios)" in capsys.readouterr().out

from datetime import date
from datetime import timedelta
from unittest.mock import Mock
import warnings
from decimal import Decimal

import pandas as pd
import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.core.models import IOLHistoricalPriceSnapshot, IOLMarketSnapshotObservation
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


def _make_asset_snapshot(simbolo: str, mercado: str = "BCBA"):
    return ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=timezone.make_aware(pd.Timestamp("2026-03-20 10:00:00").to_pydatetime()),
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=f"Activo {simbolo}",
        cantidad=10,
        comprometido=0,
        disponible_inmediato=10,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=100,
        ppc=90,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=1000,
        pais_titulo="Argentina",
        mercado=mercado,
        tipo="ACCIONES",
        moneda="ARS",
    )


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_and_upserts_rows():
    client = Mock()
    client.get_titulo.return_value = {"simbolo": "GGAL", "mercado": "BCBA", "tipo": "ACCIONES"}
    client.get_titulo_historicos.return_value = [
        {
            "fechaHora": "2026-03-18T17:00:00",
            "apertura": 100.0,
            "maximo": 110.0,
            "minimo": 95.0,
            "ultimoPrecio": 108.0,
            "volumenNominal": 1500,
        },
        {
            "fechaHora": "2026-03-19T17:00:00",
            "apertura": 108.0,
            "maximo": 111.0,
            "minimo": 104.0,
            "ultimoPrecio": 109.0,
            "volumenNominal": 1600,
        },
    ]

    service = IOLHistoricalPriceService(client=client)
    first = service.sync_symbol_history("BCBA", "GGAL")
    second = service.sync_symbol_history("BCBA", "GGAL")

    assert first["created"] == 2
    assert second["updated"] == 2
    assert IOLHistoricalPriceSnapshot.objects.count() == 2


@pytest.mark.django_db
def test_iol_historical_price_service_ignores_rows_without_date_or_close():
    client = Mock()
    client.get_titulo.return_value = {"simbolo": "GGAL", "mercado": "BCBA", "tipo": "ACCIONES"}
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 108.0},
        {"fechaHora": None, "ultimoPrecio": 109.0},
        {"fechaHora": "2026-03-19T17:00:00", "ultimoPrecio": None},
    ]

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "GGAL")

    assert result["rows_received"] == 1
    assert IOLHistoricalPriceSnapshot.objects.count() == 1


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_equity_symbols_from_yfinance():
    ParametroActivo.objects.create(
        simbolo="AAPL",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    client = Mock()
    service = IOLHistoricalPriceService(client=client)
    service._get_yfinance_historical_rows = Mock(
        return_value=[
            {"fecha": date(2026, 3, 18), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 10},
            {"fecha": date(2026, 3, 19), "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.5, "volume": 12},
        ]
    )

    result = service.sync_symbol_history("BCBA", "AAPL")

    assert result["success"] is True
    assert result["source"] == "yfinance"
    assert result["provider_ticker"] == "AAPL.BA"
    assert IOLHistoricalPriceSnapshot.objects.filter(simbolo="AAPL", source="yfinance").count() == 2
    client.get_titulo_historicos.assert_not_called()


@pytest.mark.django_db
def test_iol_historical_price_service_builds_close_series():
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 18),
        close=100,
    )
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 19),
        close=102,
    )

    dates = pd.to_datetime(["2026-03-18", "2026-03-19"])
    series = IOLHistoricalPriceService(client=Mock()).build_close_series("GGAL", "BCBA", dates)

    assert len(series) == 2
    assert float(series.iloc[0]) == 100.0
    assert float(series.iloc[1]) == 102.0


@pytest.mark.django_db
def test_iol_historical_price_service_builds_close_series_from_yfinance_when_iol_is_absent():
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="AAPL",
        mercado="BCBA",
        source="yfinance",
        fecha=date(2026, 3, 18),
        close=100,
    )
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="AAPL",
        mercado="BCBA",
        source="yfinance",
        fecha=date(2026, 3, 19),
        close=102,
    )

    dates = pd.to_datetime(["2026-03-18", "2026-03-19"])
    series = IOLHistoricalPriceService(client=Mock()).build_close_series("AAPL", "BCBA", dates)

    assert len(series) == 2
    assert float(series.iloc[0]) == 100.0
    assert float(series.iloc[1]) == 102.0


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_current_portfolio_symbols():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("AAPL", "NASDAQ")

    client = Mock()
    client.get_titulo.side_effect = [
        {"simbolo": "GGAL", "mercado": "BCBA", "tipo": "ACCIONES"},
        {"simbolo": "AAPL", "mercado": "NASDAQ", "tipo": "ACCIONES"},
    ]
    client.get_titulo_historicos.side_effect = [
        [{"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 108.0}],
        [{"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 200.0}],
    ]

    service = IOLHistoricalPriceService(client=client)
    service._get_yfinance_historical_rows = Mock(
        return_value=[
            {"fecha": date(2026, 3, 18), "open": 200.0, "high": 201.0, "low": 199.0, "close": 200.5, "volume": 15},
        ]
    )
    result = service.sync_current_portfolio_symbols()

    assert result["symbols_count"] == 2
    assert result["processed"] == 2
    assert result["success"] is True


@pytest.mark.django_db
def test_iol_historical_price_service_status_summary_reports_readiness():
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 18),
        close=100,
    )
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 19),
        close=102,
    )

    summary = IOLHistoricalPriceService(client=Mock()).get_status_summary()

    assert len(summary) == 1
    assert summary[0]["simbolo"] == "GGAL"
    assert summary[0]["rows_count"] == 2
    assert summary[0]["is_ready"] is True


@pytest.mark.django_db
def test_iol_historical_price_service_builds_current_portfolio_coverage_rows():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("AAPL", "NASDAQ")
    for day, close in [(date(2026, 3, 18), 100), (date(2026, 3, 19), 102), (date(2026, 3, 20), 103)]:
        IOLHistoricalPriceSnapshot.objects.create(
            simbolo="GGAL",
            mercado="BCBA",
            source="iol",
            fecha=day,
            close=close,
        )

    rows = IOLHistoricalPriceService(client=Mock()).get_current_portfolio_coverage_rows(minimum_ready_rows=3)

    row_by_symbol = {row["simbolo"]: row for row in rows}
    assert row_by_symbol["GGAL"]["status"] == "ready"
    assert row_by_symbol["GGAL"]["rows_count"] == 3
    assert row_by_symbol["AAPL"]["status"] == "missing"
    assert row_by_symbol["AAPL"]["rows_count"] == 0


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_only_missing_symbols_by_status():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("AAPL", "NASDAQ")
    for day, close in [(date(2026, 3, 18), 100), (date(2026, 3, 19), 102), (date(2026, 3, 20), 103)]:
        IOLHistoricalPriceSnapshot.objects.create(
            simbolo="GGAL",
            mercado="BCBA",
            source="iol",
            fecha=day,
            close=close,
        )

    client = Mock()
    client.get_titulo.return_value = {"simbolo": "AAPL", "mercado": "NASDAQ", "tipo": "ACCIONES"}
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 200.0},
    ]

    result = IOLHistoricalPriceService(client=client).sync_current_portfolio_symbols_by_status(
        statuses=("missing",),
        minimum_ready_rows=3,
    )

    assert result["selected_count"] == 1
    assert result["processed"] == 1
    assert result["success"] is True
    assert "NASDAQ:AAPL" in result["results"]
    assert "BCBA:GGAL" not in result["results"]


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_only_partial_symbols_by_status():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("AAPL", "NASDAQ")
    for day, close in [(date(2026, 3, 18), 100), (date(2026, 3, 19), 102), (date(2026, 3, 20), 103)]:
        IOLHistoricalPriceSnapshot.objects.create(
            simbolo="GGAL",
            mercado="BCBA",
            source="iol",
            fecha=day,
            close=close,
        )

    client = Mock()
    client.get_titulo.return_value = {"simbolo": "GGAL", "mercado": "BCBA", "tipo": "ACCIONES"}
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 200.0},
    ]

    result = IOLHistoricalPriceService(client=client).sync_current_portfolio_symbols_by_status(
        statuses=("partial",),
        minimum_ready_rows=5,
    )

    assert result["selected_count"] == 1
    assert result["processed"] == 1
    assert result["success"] is True
    assert "BCBA:GGAL" in result["results"]
    assert "NASDAQ:AAPL" not in result["results"]


@pytest.mark.django_db
def test_iol_historical_price_service_syncs_only_metadata_unresolved_symbols():
    _make_asset_snapshot("GGAL", "BCBA")
    unresolved = _make_asset_snapshot("MSFT", "NASDAQ")
    unresolved.descripcion = "Acción exterior"
    unresolved.save(update_fields=["descripcion"])
    caucion = _make_asset_snapshot("CAUCION", "BCBA")
    caucion.tipo = "CAUCION"
    caucion.descripcion = "Caucion colocadora"
    caucion.save(update_fields=["tipo", "descripcion"])

    client = Mock()
    client.get_titulo.return_value = {"simbolo": "MSFT", "mercado": "NASDAQ", "tipo": "ACCIONES"}
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 200.0},
    ]

    service = IOLHistoricalPriceService(client=client)
    coverage_rows = [
        {"simbolo": "GGAL", "mercado": "BCBA", "status": "ready", "eligibility_reason_key": ""},
        {"simbolo": "MSFT", "mercado": "NASDAQ", "status": "unsupported", "eligibility_reason_key": "title_metadata_unresolved"},
        {"simbolo": "CAUCION", "mercado": "BCBA", "status": "unsupported", "eligibility_reason_key": "caucion_not_title_series"},
    ]
    service.get_current_portfolio_coverage_rows = Mock(return_value=coverage_rows)

    result = service.sync_current_portfolio_symbols_by_status(
        statuses=("unsupported",),
        eligibility_reason_keys=("title_metadata_unresolved",),
    )

    assert result["selected_count"] == 1
    assert result["processed"] == 1
    assert result["eligibility_reason_keys"] == ["title_metadata_unresolved"]
    assert "NASDAQ:MSFT" in result["results"]
    assert "BCBA:CAUCION" not in result["results"]


@pytest.mark.django_db
def test_iol_historical_price_service_skips_fci_symbols_in_title_history_pipeline():
    client = Mock()
    client.get_fci.return_value = {"simbolo": "ADBAICA", "tipoFondo": "money_market"}

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "ADBAICA")

    assert result["success"] is True
    assert result["skipped"] is True
    assert result["eligibility_status"] == "unsupported_fci"
    assert "confirmado por IOL como FCI" in result["error"]
    client.get_titulo_historicos.assert_not_called()


@pytest.mark.django_db
def test_iol_historical_price_service_treats_prpedob_as_cash_management_symbol():
    client = Mock()
    client.get_fci.return_value = None

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "PRPEDOB")

    assert result["success"] is True
    assert result["skipped"] is True
    assert result["eligibility_status"] == "unsupported_fci"
    assert "cash management" in result["error"].lower()
    client.get_titulo_historicos.assert_not_called()


@pytest.mark.django_db
def test_iol_historical_price_service_marks_caucion_and_fci_as_unsupported_in_coverage_rows():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("ADBAICA", "BCBA")
    _make_asset_snapshot("PRPEDOB", "BCBA")
    caucion = _make_asset_snapshot("CAUCIÓN COLOCADORA", "BCBA")
    caucion.tipo = "CAUCION"
    caucion.descripcion = "Caución colocadora"
    caucion.save(update_fields=["tipo", "descripcion"])
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 18),
        close=100,
    )
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 19),
        close=102,
    )
    IOLHistoricalPriceSnapshot.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source="iol",
        fecha=date(2026, 3, 20),
        close=103,
    )

    rows = IOLHistoricalPriceService(client=Mock()).get_current_portfolio_coverage_rows(minimum_ready_rows=3)

    row_by_symbol = {row["simbolo"]: row for row in rows}
    assert row_by_symbol["GGAL"]["status"] == "ready"
    assert row_by_symbol["ADBAICA"]["status"] == "unsupported"
    assert row_by_symbol["PRPEDOB"]["status"] == "unsupported"
    assert row_by_symbol["PRPEDOB"]["eligibility_status"] == "unsupported_fci"
    assert "confirmado por iol como fci" in row_by_symbol["ADBAICA"]["eligibility_reason"].lower()
    assert row_by_symbol["ADBAICA"]["eligibility_source_key"] == "fci_confirmation"
    assert row_by_symbol["CAUCIÓN COLOCADORA"]["status"] == "unsupported"
    assert "caución" in row_by_symbol["CAUCIÓN COLOCADORA"]["eligibility_reason"].lower()


@pytest.mark.django_db
def test_iol_historical_price_service_skips_symbols_unresolved_by_iol_metadata():
    client = Mock()
    client.get_titulo.return_value = None
    client.get_fci.return_value = None
    client.get_titulo_market_snapshot.return_value = None

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "GGAL")

    assert result["success"] is True
    assert result["skipped"] is True
    assert result["eligibility_status"] == "unsupported"
    assert "metadata" in result["error"].lower()
    client.get_titulo_historicos.assert_not_called()


@pytest.mark.django_db
def test_iol_historical_price_service_uses_market_snapshot_when_title_metadata_is_missing():
    client = Mock()
    client.get_titulo.return_value = None
    client.get_fci.return_value = None
    client.get_titulo_market_snapshot.return_value = {
        "simbolo": "GGAL",
        "mercado": "bCBA",
        "tipo": "acciones",
        "descripcionTitulo": "Grupo Financiero Galicia",
    }
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 108.0},
    ]

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "GGAL")

    assert result["success"] is True
    assert result["mercado"] == "bCBA"
    client.get_titulo_market_snapshot.assert_called()
    client.get_titulo_historicos.assert_called_once_with("bCBA", "GGAL", params=None)


@pytest.mark.django_db
def test_iol_historical_price_service_market_snapshot_can_confirm_unsupported_symbol():
    client = Mock()
    client.get_titulo.return_value = None
    client.get_fci.return_value = None
    client.get_titulo_market_snapshot.return_value = {
        "simbolo": "CAUCIÓN COLOCADORA",
        "mercado": "bcba",
        "tipo": "caucionespesos",
        "descripcionTitulo": "Caución En Pesos",
    }

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "CAUCIÓN COLOCADORA")

    assert result["success"] is True
    assert result["skipped"] is True
    assert result["eligibility_status"] == "unsupported"
    assert "caución" in result["error"].lower()
    client.get_titulo_historicos.assert_not_called()


@pytest.mark.django_db
def test_iol_historical_price_service_resolves_market_using_known_aliases():
    client = Mock()
    client.get_titulo.side_effect = [
        None,
        {"simbolo": "GGAL", "mercado": "bCBA", "tipo": "ACCIONES"},
    ]
    client.get_fci.return_value = None
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-18T17:00:00", "ultimoPrecio": 108.0},
    ]

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "GGAL")

    assert result["success"] is True
    assert result["mercado"] == "bCBA"
    assert client.get_titulo.call_args_list[0].args == ("BCBA", "GGAL")
    assert client.get_titulo.call_args_list[1].args == ("bCBA", "GGAL")
    client.get_titulo_historicos.assert_called_once_with("bCBA", "GGAL", params=None)


@pytest.mark.django_db
def test_iol_historical_price_service_builds_current_portfolio_market_snapshot_rows():
    _make_asset_snapshot("GGAL", "BCBA")
    _make_asset_snapshot("AAPL", "NASDAQ")
    fci = _make_asset_snapshot("ADBAICA", "BCBA")
    fci.tipo = "FondoComundeInversion"
    fci.descripcion = "Adcap Cobertura"
    fci.save(update_fields=["tipo", "descripcion"])

    client = Mock()
    def _snapshot_side_effect(mercado, simbolo, params=None):
        if simbolo == "GGAL":
            return {
                "simbolo": "GGAL",
                "mercado": "bcba",
                "tipo": "acciones",
                "descripcionTitulo": "Grupo Financiero Galicia",
                "ultimoPrecio": 1000,
                "variacion": 1.5,
                "fechaHora": "2026-03-20T16:59:46.4181717-03:00",
                "cantidadOperaciones": 321,
                "puntas": [
                    {
                        "precioCompra": 995,
                        "precioVenta": 1000,
                        "cantidadCompra": 10,
                        "cantidadVenta": 12,
                    }
                ],
                "plazo": "t1",
                "cantidadMinima": 1,
            }
        return None

    client.get_titulo_market_snapshot.side_effect = _snapshot_side_effect

    rows = IOLHistoricalPriceService(client=client).get_current_portfolio_market_snapshot_rows(limit=10)

    row_by_symbol = {row["simbolo"]: row for row in rows}
    assert row_by_symbol["GGAL"]["snapshot_status"] == "available"
    assert row_by_symbol["GGAL"]["snapshot_source_key"] == "cotizacion_detalle"
    assert row_by_symbol["GGAL"]["puntas_count"] == 1
    assert row_by_symbol["GGAL"]["spread_abs"] == 5
    assert row_by_symbol["GGAL"]["cantidad_operaciones"] == 321
    assert row_by_symbol["AAPL"]["snapshot_status"] == "missing"
    assert row_by_symbol["AAPL"]["snapshot_reason_key"] == "market_snapshot_unavailable"
    assert row_by_symbol["ADBAICA"]["snapshot_status"] == "unsupported"
    assert row_by_symbol["ADBAICA"]["snapshot_source_key"] == "local_classification"
    called_pairs = {(call.args[0], call.args[1], (call.kwargs.get("params") or {}).get("plazo")) for call in client.get_titulo_market_snapshot.call_args_list}
    assert ("BCBA", "GGAL", "t1") in called_pairs
    assert any(args[1] == "AAPL" and args[2] == "t1" for args in called_pairs)


@pytest.mark.django_db
def test_iol_historical_price_service_marks_snapshot_fallback_source_when_detail_keys_are_absent():
    _make_asset_snapshot("GGAL", "BCBA")

    client = Mock()
    client.get_titulo_market_snapshot.return_value = {
        "ultimoPrecio": 1000,
        "variacion": 1.5,
        "fechaHora": "2026-03-20T16:59:46.4181717-03:00",
        "descripcionTitulo": "Grupo Financiero Galicia",
        "puntas": [],
        "cantidadOperaciones": 0,
    }

    rows = IOLHistoricalPriceService(client=client).get_current_portfolio_market_snapshot_rows(limit=10)

    assert rows[0]["snapshot_status"] == "available"
    assert rows[0]["snapshot_source_key"] == "cotizacion"
    assert rows[0]["snapshot_source_label"] == "Cotizacion fallback"


@pytest.mark.django_db
def test_iol_historical_price_service_marks_mobile_snapshot_source_when_present():
    _make_asset_snapshot("GGAL", "BCBA")

    client = Mock()
    client.get_titulo_market_snapshot.return_value = {
        "simbolo": "GGAL",
        "mercado": "bcba",
        "tipo": "acciones",
        "plazo": "t1",
        "_snapshot_source_key": "cotizacion_detalle_mobile",
        "fechaHora": "2026-03-20T16:59:46.4181717-03:00",
        "cantidadOperaciones": 582,
        "puntas": [{"precioCompra": 995, "precioVenta": 1000}],
    }

    rows = IOLHistoricalPriceService(client=client).get_current_portfolio_market_snapshot_rows(limit=10)

    assert rows[0]["snapshot_status"] == "available"
    assert rows[0]["snapshot_source_key"] == "cotizacion_detalle_mobile"
    assert rows[0]["snapshot_source_label"] == "CotizacionDetalleMobile"


def test_iol_historical_price_service_summarizes_market_snapshot_rows():
    summary = IOLHistoricalPriceService.summarize_market_snapshot_rows(
        [
            {"snapshot_status": "available", "snapshot_source_key": "cotizacion_detalle_mobile", "puntas_count": 2},
            {"snapshot_status": "available", "snapshot_source_key": "cotizacion", "puntas_count": 0},
            {"snapshot_status": "missing", "snapshot_source_key": "", "puntas_count": 0},
            {"snapshot_status": "unsupported", "snapshot_source_key": "local_classification", "puntas_count": 0},
        ]
    )

    assert summary == {
        "total_symbols": 4,
        "available_count": 2,
        "missing_count": 1,
        "unsupported_count": 1,
        "detail_count": 1,
        "fallback_count": 1,
        "order_book_count": 1,
        "overall_status": "partial",
    }


@pytest.mark.django_db
def test_iol_historical_price_service_refreshes_and_reads_cached_market_snapshot_payload():
    cache.delete(IOLHistoricalPriceService.MARKET_SNAPSHOT_CACHE_KEY)

    service = IOLHistoricalPriceService(client=Mock())
    service.get_current_portfolio_market_snapshot_rows = Mock(
        return_value=[
            {
                "simbolo": "GGAL",
                "snapshot_status": "available",
                "snapshot_source_key": "cotizacion_detalle",
                "puntas_count": 1,
            }
        ]
    )

    payload = service.refresh_cached_current_portfolio_market_snapshot(limit=12)

    assert payload["summary"]["available_count"] == 1
    assert payload["limit"] == 12
    assert payload["rows"][0]["simbolo"] == "GGAL"
    assert IOLHistoricalPriceService.get_cached_current_portfolio_market_snapshot() == payload


@pytest.mark.django_db
def test_iol_historical_price_service_rebuilds_market_snapshot_payload_from_persisted_observations():
    cache.delete(IOLHistoricalPriceService.MARKET_SNAPSHOT_CACHE_KEY)
    _make_asset_snapshot("GGAL", "BCBA")
    now = timezone.now()
    IOLMarketSnapshotObservation.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source_key="cotizacion_detalle",
        snapshot_status="available",
        captured_at=now - timedelta(minutes=5),
        captured_date=now.date(),
        descripcion="Grupo Galicia",
        tipo="ACCIONES",
        plazo="T1",
        ultimo_precio=Decimal("1234.50"),
        variacion=Decimal("1.75"),
        cantidad_operaciones=320,
        puntas_count=2,
        spread_abs=Decimal("5.00"),
        spread_pct=Decimal("0.40"),
    )

    payload = IOLHistoricalPriceService.get_cached_current_portfolio_market_snapshot()

    assert payload is not None
    assert payload["source"] == "persisted_observations"
    assert payload["summary"]["available_count"] == 1
    assert payload["summary"]["missing_count"] == 0
    assert payload["plazo"] == "t1"
    assert payload["plazo_comparison"]["summary"]["total_symbols"] == 1
    assert payload["plazo_comparison"]["summary"]["t1_only_count"] == 1
    assert payload["rows"][0]["simbolo"] == "GGAL"
    assert payload["rows"][0]["snapshot_status"] == "available"
    assert payload["rows"][0]["ultimo_precio"] == Decimal("1234.50")
    assert cache.get(IOLHistoricalPriceService.MARKET_SNAPSHOT_CACHE_KEY) == payload


@pytest.mark.django_db
def test_iol_historical_price_service_refresh_and_persist_includes_persistence_summary():
    cache.delete(IOLHistoricalPriceService.MARKET_SNAPSHOT_CACHE_KEY)

    service = IOLHistoricalPriceService(client=Mock())
    service.refresh_cached_current_portfolio_market_snapshot = Mock(
        return_value={
            "rows": [
                {
                    "simbolo": "GGAL",
                    "mercado": "BCBA",
                    "snapshot_status": "available",
                    "snapshot_source_key": "cotizacion_detalle",
                    "fecha_hora": "2026-03-21T10:00:00-03:00",
                    "cantidad_operaciones": 100,
                    "puntas_count": 1,
                }
            ],
            "summary": {"available_count": 1},
            "refreshed_at": "2026-03-21T10:00:00-03:00",
        }
    )
    service.get_current_portfolio_market_snapshot_rows_by_plazo = Mock(
        return_value=[
            {
                "simbolo": "GGAL",
                "mercado": "BCBA",
                "snapshot_status": "available",
                "snapshot_source_key": "cotizacion_detalle_mobile",
                "fecha_hora": "2026-03-21T10:00:00-03:00",
                "cantidad_operaciones": 60,
                "puntas_count": 1,
                "plazo": "t0",
            }
        ]
    )
    service.build_current_portfolio_market_plazo_comparison_payload = Mock(
        return_value={
            "summary": {
                "total_symbols": 1,
                "both_available_count": 1,
                "t0_only_count": 0,
                "t1_only_count": 0,
                "t0_preferred_count": 1,
                "t1_preferred_count": 0,
                "neutral_count": 0,
            },
            "rows": [
                {
                    "simbolo": "GGAL",
                    "mercado": "BCBA",
                    "recommended_plazo": "t0",
                    "recommended_label": "Preferir t0",
                    "recommendation_reason": "t0 muestra menor spread visible.",
                }
            ],
        }
    )

    payload = service.refresh_and_persist_current_portfolio_market_snapshot(limit=25)

    assert payload["persistence"]["persisted_count"] == 2
    assert payload["persistence"]["t1"]["persisted_count"] == 1
    assert payload["persistence"]["t0"]["persisted_count"] == 1
    assert payload["plazo_comparison"]["summary"]["t0_preferred_count"] == 1
    assert IOLMarketSnapshotObservation.objects.count() == 2


@pytest.mark.django_db
def test_iol_historical_price_service_persists_available_market_snapshot_rows():
    service = IOLHistoricalPriceService(client=Mock())
    payload = {
        "refreshed_at": "2026-03-21T10:00:00-03:00",
        "rows": [
            {
                "simbolo": "GGAL",
                "mercado": "BCBA",
                "descripcion": "Grupo Galicia",
                "tipo": "ACCIONES",
                "snapshot_status": "available",
                "snapshot_source_key": "cotizacion_detalle",
                "fecha_hora": "2026-03-21T09:58:00-03:00",
                "ultimo_precio": Decimal("100"),
                "variacion": Decimal("1.25"),
                "cantidad_operaciones": 240,
                "puntas_count": 3,
                "spread_abs": Decimal("0.50"),
                "spread_pct": Decimal("0.50"),
                "plazo": "T0",
            },
            {
                "simbolo": "AAPL",
                "mercado": "NASDAQ",
                "snapshot_status": "missing",
            },
        ],
    }

    summary = service.persist_market_snapshot_payload(payload)

    assert summary["persisted_count"] == 1
    assert summary["skipped"] == 1
    observation = IOLMarketSnapshotObservation.objects.get(simbolo="GGAL")
    assert observation.source_key == "cotizacion_detalle"
    assert observation.cantidad_operaciones == 240
    assert observation.puntas_count == 3


@pytest.mark.django_db
def test_iol_historical_price_service_builds_recent_market_history_rows():
    _make_asset_snapshot("GGAL", "BCBA")
    now = timezone.now()
    IOLMarketSnapshotObservation.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source_key="cotizacion_detalle",
        snapshot_status="available",
        captured_at=now - timedelta(days=1),
        captured_date=(now - timedelta(days=1)).date(),
        cantidad_operaciones=420,
        puntas_count=1,
        spread_pct=Decimal("0.40"),
    )
    IOLMarketSnapshotObservation.objects.create(
        simbolo="GGAL",
        mercado="BCBA",
        source_key="cotizacion_detalle",
        snapshot_status="available",
        captured_at=now - timedelta(days=2),
        captured_date=(now - timedelta(days=2)).date(),
        cantidad_operaciones=380,
        puntas_count=1,
        spread_pct=Decimal("0.60"),
    )

    rows = IOLHistoricalPriceService(client=Mock()).get_recent_market_history_rows(lookback_days=7)

    assert len(rows) == 1
    assert rows[0]["simbolo"] == "GGAL"
    assert rows[0]["observations_count"] == 2
    assert rows[0]["quality_status"] == "strong"
    assert rows[0]["avg_operations"] == 400


def test_iol_historical_price_service_summarizes_recent_market_history_rows():
    summary = IOLHistoricalPriceService.summarize_recent_market_history_rows(
        [
            {"quality_status": "strong"},
            {"quality_status": "watch"},
            {"quality_status": "weak"},
            {"quality_status": "insufficient"},
        ]
    )

    assert summary == {
        "total_symbols": 4,
        "strong_count": 1,
        "watch_count": 1,
        "weak_count": 1,
        "insufficient_count": 1,
        "overall_status": "weak",
    }


def test_iol_historical_price_service_formats_snapshot_datetime_without_nanosecond_warning():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        formatted = IOLHistoricalPriceService._format_snapshot_datetime(
            "2026-03-20T16:59:46.4181717-03:00"
        )

    assert formatted == "2026-03-20 16:59"
    assert not any("Discarding nonzero nanoseconds" in str(item.message) for item in caught)


def test_iol_historical_price_service_candidate_markets_dedupes_and_keeps_primary_first():
    candidates = IOLHistoricalPriceService._candidate_markets("BCBA")

    assert candidates[0] == "BCBA"
    assert "bCBA" in candidates
    assert "bcba" in candidates
    assert len(candidates) == len(set(candidates))


@pytest.mark.django_db
def test_iol_historical_price_service_confirms_fci_when_title_metadata_is_missing():
    client = Mock()
    client.get_titulo.return_value = None
    client.get_fci.return_value = {"simbolo": "IOLPORA", "tipoFondo": "money_market"}

    result = IOLHistoricalPriceService(client=client).sync_symbol_history("BCBA", "IOLPORA")

    assert result["success"] is True
    assert result["skipped"] is True
    assert result["eligibility_status"] == "unsupported_fci"
    assert "confirmado por IOL como FCI" in result["error"]
    client.get_titulo_historicos.assert_not_called()


def _make_position(simbolo, tipo):
    activo = _make_asset_snapshot(simbolo, "bcba")
    ActivoPortafolioSnapshot.objects.filter(pk=activo.pk).update(tipo=tipo)


@pytest.fixture
def sin_referencia(monkeypatch):
    """Solo la cartera: el CEDEAR de referencia tiene sus propias pruebas."""
    monkeypatch.setattr(IOLHistoricalPriceService, "_es_referencia", lambda self, row: True)
    monkeypatch.setattr(IOLHistoricalPriceService, "_cubre_el_principio", lambda self, pedido: True)


def _serie(*dias, cierre=100.0):
    return [{"fecha": dia, "close": cierre, "volume": 10} for dia in dias]


@pytest.mark.django_db
def test_sync_precios_asks_iol_when_yahoo_has_only_a_few_days(sin_referencia):
    _make_position("XLV", "CEDEARS")
    client = Mock()
    client.get_titulo.return_value = {"simbolo": "XLV", "mercado": "bcba", "tipo": "CEDEARS"}
    client.get_titulo_historicos.return_value = [
        {"fechaHora": "2026-03-19T17:00:21.2", "ultimoPrecio": 50.0},
        {"fechaHora": "2026-03-19T11:05:00", "ultimoPrecio": 48.0},
        {"fechaHora": "2026-03-18T17:00:06.257", "ultimoPrecio": 49.0},
    ]
    service = IOLHistoricalPriceService(client=client)
    service._get_yfinance_historical_rows = Mock(return_value=_serie(date(2026, 3, 19)))

    assert service.sync_precios_activos()["XLV"]["success"] is True
    de_iol = IOLHistoricalPriceSnapshot.objects.filter(source="iol").order_by("fecha")
    assert [int(item.close) for item in de_iol] == [49, 50]

    service.sync_precios_activos()
    assert client.get_titulo_historicos.call_args.kwargs["params"] == {"fecha_desde": date(2026, 3, 19)}


@pytest.mark.django_db
def test_sync_precios_asks_yahoo_only_for_new_days_and_skips_funds(monkeypatch, sin_referencia):
    monkeypatch.setattr("apps.core.services.iol_historical_price_service.MIN_RUEDAS", 1)
    _make_position("AAPL", "CEDEARS")
    _make_position("IOLDOLD", "FondoComundeInversion")
    service = IOLHistoricalPriceService(client=Mock())
    service._get_yfinance_historical_rows = Mock(
        side_effect=[_serie(date(2026, 3, 18), date(2026, 3, 19)), _serie(date(2026, 3, 19), cierre=105.0)]
    )

    assert list(service.sync_precios_activos()) == ["AAPL"]
    second = service.sync_precios_activos()["AAPL"]

    pedidos = [call.kwargs["params"] for call in service._get_yfinance_historical_rows.call_args_list]
    assert pedidos == [None, {"fecha_desde": date(2026, 3, 19)}]
    assert (second["created"], second["updated"]) == (0, 1)
    # El ultimo dia se corrige: pudo guardarse con la rueda abierta.
    assert IOLHistoricalPriceSnapshot.objects.get(fecha=date(2026, 3, 19)).close == Decimal("105")


@pytest.mark.django_db
def test_sync_precios_isolates_failures_and_falls_back_to_iol(sin_referencia):
    _make_position("DISN", "CEDEARS")
    _make_position("GD30", "TitulosPublicos")
    _make_position("KO", "CEDEARS")
    client = Mock()
    client.get_titulo.side_effect = lambda mercado, simbolo: {"simbolo": simbolo, "mercado": "BCBA", "tipo": "x"}
    client.get_titulo_historicos.side_effect = lambda mercado, simbolo, params=None: (
        [{"fechaHora": "2026-03-19T17:00:00", "ultimoPrecio": 50.0}] if simbolo == "DISN" else []
    )

    def yahoo(*, ticker, params=None):
        if ticker == "KO.BA":
            raise RuntimeError("sin conexion")
        return None

    service = IOLHistoricalPriceService(client=client)
    service._get_yfinance_historical_rows = yahoo

    resultados = service.sync_precios_activos()

    assert {simbolo: item["success"] for simbolo, item in resultados.items()} == {
        "DISN": True,
        "GD30": False,
        "KO": False,
    }
    assert resultados["GD30"]["error"] == "IOL no devolvio precios"
    estado = {item["posicion"]["simbolo"]: item["hasta"] for item in service.get_estado_precios()}
    assert estado == {"DISN": date(2026, 3, 19), "GD30": None, "KO": None}


def _yahoo_de_prueba(pedidos):
    """Responde como Yahoo: sin fechas devuelve un anio; con fechas, lo pedido."""
    hoy = date.today()

    def responder(*, ticker, params=None):
        pedidos.append((ticker, params))
        params = params or {}
        desde = params.get("desde") or params.get("fecha_desde") or hoy - timedelta(days=365)
        return _serie(*[dia.date() for dia in pd.bdate_range(desde, hoy)])

    return responder


@pytest.mark.django_db
@pytest.mark.parametrize("en_cartera", [True, False])
def test_reference_cedear_is_updated_whether_or_not_it_is_held(en_cartera):
    _make_position("SPY" if en_cartera else "KO", "CEDEARS")
    service, pedidos = IOLHistoricalPriceService(client=Mock()), []
    service._get_yfinance_historical_rows = _yahoo_de_prueba(pedidos)

    resultados = service.sync_precios_activos()

    assert list(resultados) == (["SPY"] if en_cartera else ["KO", "SPY"])
    assert all(item["success"] for item in resultados.values())
    # Un anio no alcanza para 12 meses completos: lo que falta se pide una sola vez.
    primero = IOLHistoricalPriceSnapshot.objects.filter(simbolo="SPY", mercado="bcba").earliest("fecha").fecha
    assert (date.today() - primero).days >= 400
    assert [ticker for ticker, _ in pedidos].count("SPY.BA") == 2

    pedidos.clear()
    service.sync_precios_activos()
    de_spy = [params for ticker, params in pedidos if ticker == "SPY.BA"]
    assert len(de_spy) == 1 and "fecha_desde" in de_spy[0]
    # En la pagina siguen figurando solo los activos que se tienen.
    assert [item["posicion"]["simbolo"] for item in service.get_estado_precios()] == ["SPY" if en_cartera else "KO"]


def test_yahoo_rows_without_volume_are_not_trading_days(monkeypatch):
    historial = pd.DataFrame(
        {"Open": [1.0, 1.0], "High": [1.0, 1.0], "Low": [1.0, 1.0], "Close": [10.0, 11.0], "Volume": [0, 5]},
        index=pd.to_datetime(["2026-03-18", "2026-03-19"]),
    )
    monkeypatch.setattr("yfinance.Ticker", lambda ticker: Mock(history=Mock(return_value=historial)))
    service = IOLHistoricalPriceService(client=Mock())

    assert [row["fecha"] for row in service._get_yfinance_historical_rows(ticker="X.BA")] == [date(2026, 3, 19)]

    historial["Volume"] = 0
    assert service._get_yfinance_historical_rows(ticker="X.BA") is None

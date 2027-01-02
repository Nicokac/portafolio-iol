from decimal import Decimal

import pytest
from django.utils import timezone

from apps.core.models import SensitiveActionAudit
from apps.operaciones_iol.models import OperacionIOL
from apps.operaciones_iol.selectors import (
    apply_operation_filters,
    build_operation_audit_summary_context,
    build_operation_execution_analytics_context,
    build_operation_filter_context,
    build_operation_row,
    build_operation_totals,
    get_operation_subset_for_country_backfill,
    get_operation_subset_for_detail_enrichment,
    get_simbolos_operados,
    normalize_operation_filters,
)


def _op(numero, tipo="Compra", simbolo="GGAL", **campos):
    valores = {
        "fecha_orden": timezone.now(), "estado": "terminada", "mercado": "BCBA", "modalidad": "precio_Mercado", **campos,
    }
    return OperacionIOL.objects.create(numero=numero, tipo=tipo, simbolo=simbolo, **valores)


def test_normalize_operation_filters_discards_invalid_values():
    assert normalize_operation_filters(
        {"buscar": " ggal ", "tipo": "otro", "fecha_desde": "2026-02-31", "fecha_hasta": "2026-03-21"}
    ) == {"buscar": "ggal", "tipo": "", "fecha_desde": "", "fecha_hasta": "2026-03-21"}


@pytest.mark.django_db
@pytest.mark.parametrize("filtros,esperado", [
    ({}, {"100", "101", "102", "103", "104", "105"}),
    ({"buscar": "ko"}, {"101", "102"}),
    ({"buscar": "gg"}, {"100"}),
    ({"buscar": "103"}, {"103"}),
    ({"tipo": "compras"}, {"100", "105"}),
    ({"tipo": "ventas"}, {"104"}),
    ({"tipo": "cobros"}, {"101", "102"}),
    ({"tipo": "fondos"}, {"103"}),
    ({"fecha_desde": "2026-03-05"}, {"104", "105"}),
    ({"fecha_hasta": "2026-03-05"}, {"100", "101", "102", "103", "104"}),
])
def test_apply_operation_filters(filtros, esperado):
    vieja, limite, nueva = (
        timezone.make_aware(timezone.datetime(2026, 3, dia, 12)) for dia in (1, 5, 9)
    )
    _op("100", fecha_orden=vieja)
    _op("101", "Pago de Dividendos", "KO", fecha_orden=vieja)
    _op("102", "Pago de Dividendos", "KO US$", fecha_orden=vieja)
    _op("103", "Suscripción FCI", "FONDO", fecha_orden=vieja)
    _op("104", "Venta", "KOLD", fecha_orden=limite)
    _op("105", "Suscripción Primaria", "BONO", fecha_orden=nueva)

    resultado = apply_operation_filters(OperacionIOL.objects.all(), normalize_operation_filters(filtros))

    assert set(resultado.values_list("numero", flat=True)) == esperado


@pytest.mark.django_db
def test_operations_with_the_same_time_keep_a_stable_order():
    ahora = timezone.now()
    ids = [_op(str(numero), fecha_orden=ahora).id for numero in range(200, 205)]

    resultado = apply_operation_filters(OperacionIOL.objects.all(), {})

    assert list(resultado.values_list("id", flat=True)) == ids[::-1]


def test_build_operation_filter_context_keeps_search_when_changing_period():
    contexto = build_operation_filter_context({"buscar": "KO", "tipo": "cobros", "fecha_desde": "", "fecha_hasta": ""})
    periodos = {periodo["nombre"]: periodo for periodo in contexto["periodos"]}

    assert contexto["query_string"] == "buscar=KO&tipo=cobros"
    assert periodos["Todo"]["activo"] and not periodos["Este año"]["activo"]
    assert periodos["Este año"]["query_string"] == f"buscar=KO&tipo=cobros&fecha_desde={timezone.localdate().year}-01-01"
    assert build_operation_filter_context({})["has_active_filters"] is False


@pytest.mark.django_db
def test_get_simbolos_operados_joins_dollar_payments():
    _op("1", simbolo="KO")
    _op("2", "Pago de Dividendos", "KO US$")

    assert get_simbolos_operados() == ["KO"]


@pytest.mark.django_db
@pytest.mark.parametrize("campos,signo,nota", [
    ({"monto_operado": Decimal("10")}, "$", ""),
    ({"monto_operado": Decimal("10"), "moneda": "dolar_Estadounidense"}, "US$", ""),
    ({"monto_operado": Decimal("10"), "simbolo": "KO US$"}, "US$", ""),
    ({"monto_operado": Decimal("10"), "simbolo": "FONDO"}, "US$", ""),
    ({"tipo": "Pago de Dividendos", "aranceles_ars": Decimal("3")}, "$", "Solo gastos"),
    ({"tipo": "Pago de Dividendos", "cantidad_operada": Decimal("3")}, "$", "Recibiste títulos"),
    ({"tipo": "Pago de Amortización"}, "$", "Baja del título"),
    ({"tipo": "Pago de Dividendos"}, "$", "Sin importe"),
])
def test_build_operation_row_shows_currency_and_explains_missing_amount(campos, signo, nota):
    fila = build_operation_row(_op("1", **campos), frozenset({"FONDO"}))

    assert (fila["signo"], fila["nota"]) == (signo, nota)
    assert fila["estado"] == ""


@pytest.mark.django_db
def test_build_operation_row_shows_state_only_when_not_finished():
    assert build_operation_row(_op("1", estado="pendiente"))["estado"] == "Pendiente"


@pytest.mark.django_db
def test_build_operation_totals_never_adds_pesos_and_dollars():
    _op("1", monto_operado=Decimal("1000"), aranceles_ars=Decimal("5"))
    _op("2", monto_operado=Decimal("20"), moneda="dolar_Estadounidense", aranceles_ars=Decimal("7"), aranceles_usd=Decimal("1"))
    _op("3", "Rescate FCI", "FONDO", monto=Decimal("30"))
    _op("4", "Pago de Renta", "BONO", monto_operado=Decimal("40"))
    _op("5", estado="cancelada", monto=Decimal("9999"), aranceles_ars=Decimal("99"))

    totales = build_operation_totals(OperacionIOL.objects.all(), frozenset({"FONDO"}))

    assert totales["cantidad"] == 5
    assert [(item["nombre"], item["ars"], item["usd"]) for item in totales["tarjetas"]] == [
        ("Comprado", 1000, 20), ("Vendido", 0, 30), ("Cobrado", 40, 0), ("Comisiones y gastos", 12, 1),
    ]


@pytest.mark.django_db
def test_execution_cost_ignores_dollar_operations():
    _op("1", monto_operado=Decimal("1000"), aranceles_ars=Decimal("5"), operaciones_detalle=[{}, {}])
    _op("2", monto_operado=Decimal("10"), moneda="dolar_Estadounidense", aranceles_ars=Decimal("900"), operaciones_detalle=[{}])
    _op("3")

    contexto = build_operation_execution_analytics_context(OperacionIOL.objects.all())

    assert contexto["fee_over_visible_amount_pct"] == Decimal("0.50")
    assert contexto["observed_cost_status"] == "watch"
    assert (contexto["fee_visible_count"], contexto["fee_visible_pct"]) == (2, Decimal("66.67"))
    assert (contexto["fragmented_count"], contexto["fragmented_pct"]) == (1, Decimal("50.00"))


@pytest.mark.django_db
@pytest.mark.parametrize("gastos,estado", [(None, "missing"), ("1", "low"), ("10", "high")])
def test_execution_cost_status(gastos, estado):
    _op("1", monto_operado=Decimal("1000"), aranceles_ars=gastos and Decimal(gastos))

    assert build_operation_execution_analytics_context(OperacionIOL.objects.all())["observed_cost_status"] == estado


@pytest.mark.django_db
def test_get_operation_subset_for_detail_enrichment_returns_only_current_page_missing_detail():
    for index in range(30):
        payload = {
            "numero": f"OP-{index:02d}",
            "fecha_orden": timezone.now() - timezone.timedelta(minutes=index),
            "tipo": "Compra",
            "estado": "Terminada",
            "mercado": "BCBA",
            "simbolo": f"SYM{index:02d}",
            "modalidad": "precio_Mercado",
        }
        if index == 0:
            payload["moneda"] = "peso_Argentino"
        OperacionIOL.objects.create(**payload)

    queryset = OperacionIOL.objects.all()
    subset_page_1 = get_operation_subset_for_detail_enrichment(queryset, page_number=1, page_size=25)
    subset_page_2 = get_operation_subset_for_detail_enrichment(queryset, page_number=2, page_size=25)

    assert len(subset_page_1) == 24
    assert all(not operacion.moneda for operacion in subset_page_1)
    assert len(subset_page_2) == 5


@pytest.mark.django_db
def test_get_operation_subset_for_country_backfill_returns_only_current_page_missing_country():
    for index in range(30):
        payload = {
            "numero": f"OPC-{index:02d}",
            "fecha_orden": timezone.now() - timezone.timedelta(minutes=index),
            "tipo": "Compra",
            "estado": "Terminada",
            "mercado": "BCBA",
            "simbolo": f"SYM{index:02d}",
            "modalidad": "precio_Mercado",
        }
        if index == 0:
            payload["pais_consulta"] = "argentina"
        OperacionIOL.objects.create(**payload)

    queryset = OperacionIOL.objects.all()
    subset_page_1 = get_operation_subset_for_country_backfill(queryset, page_number=1, page_size=25)
    subset_page_2 = get_operation_subset_for_country_backfill(queryset, page_number=2, page_size=25)

    assert len(subset_page_1) == 24
    assert all(not operacion.pais_consulta for operacion in subset_page_1)
    assert len(subset_page_2) == 5


@pytest.mark.django_db
def test_build_operation_audit_summary_context_returns_latest_rows_per_action(django_user_model):
    user = django_user_model.objects.create_user(username="audit-ops-user", password="testpass123")
    SensitiveActionAudit.objects.create(
        user=user,
        action="sync_operaciones_filtered",
        status="failed",
        details={"page": "1"},
    )
    SensitiveActionAudit.objects.create(
        user=user,
        action="sync_operaciones_filtered",
        status="success",
        details={"page": "2"},
    )
    SensitiveActionAudit.objects.create(
        user=user,
        action="enrich_operaciones_filtered_details",
        status="success",
        details={"selected_count": 3},
    )

    context = build_operation_audit_summary_context()

    assert context["summary"]["tracked_count"] == 3
    assert context["summary"]["success_count"] == 2
    assert context["summary"]["failed_count"] == 0
    assert context["summary"]["missing_count"] == 1
    assert context["rows"][0]["action"] == "sync_operaciones_filtered"
    assert context["rows"][0]["status"] == "success"
    assert context["rows"][0]["user_label"] == "audit-ops-user"
    assert context["rows"][0]["filters_label"] == "Sin filtros"
    assert context["rows"][0]["summary_label"] == "Se pidieron las operaciones a IOL"
    assert context["rows"][1]["action"] == "enrich_operaciones_filtered_details"
    assert context["rows"][1]["status_label"] == "Bien"
    assert context["rows"][1]["summary_label"] == "Completadas 0 de 3"
    assert context["rows"][2]["action"] == "backfill_operaciones_filtered_country"
    assert context["rows"][2]["status"] == "missing"
    assert context["rows"][2]["created_at_label"] == "Sin registros"


@pytest.mark.django_db
def test_build_operation_audit_summary_context_formats_filters_and_failures(django_user_model):
    user = django_user_model.objects.create_user(username="audit-ops-user-2", password="testpass123")
    SensitiveActionAudit.objects.create(
        user=user,
        action="enrich_operaciones_filtered_details",
        status="failed",
        details={
            "filters": {
                "numero": "167788363",
                "estado": "terminada",
                "pais": "estados_Unidos",
                "fecha_desde": "2026-03-01",
                "fecha_hasta": "2026-03-21",
            },
            "selected_count": 2,
            "success_count": 1,
            "failed_numbers": ["A", "B", "C", "D"],
        },
    )

    context = build_operation_audit_summary_context()
    enrich_row = next(row for row in context["rows"] if row["action"] == "enrich_operaciones_filtered_details")

    assert "Número 167788363" in enrich_row["filters_label"]
    assert "Estado terminada" in enrich_row["filters_label"]
    assert "País estados_Unidos" in enrich_row["filters_label"]
    assert "Fechas 2026-03-01 a 2026-03-21" in enrich_row["filters_label"]
    assert enrich_row["summary_label"] == "Completadas 1 de 2"
    assert enrich_row["failed_items_label"] == "Fallidas: A, B, C"
@pytest.mark.django_db
def test_build_operation_audit_summary_context_covers_backfill_failures_and_limit():
    SensitiveActionAudit.objects.create(
        action="sync_operaciones_filtered",
        status="success",
        details={"filters": {"estado": "todas"}},
    )
    SensitiveActionAudit.objects.create(
        action="enrich_operaciones_filtered_details",
        status="success",
        details={"selected_count": 2, "success_count": 2},
    )
    SensitiveActionAudit.objects.create(
        action="backfill_operaciones_filtered_country",
        status="failed",
        details={
            "selected_count": 4,
            "resolved_count": 1,
            "unresolved_numbers": ["OP-1", "OP-2", "OP-3", "OP-4"],
        },
    )

    context = build_operation_audit_summary_context(limit=3)

    assert context["summary"]["tracked_count"] == 3
    assert context["summary"]["success_count"] == 2
    assert context["summary"]["failed_count"] == 1
    backfill_row = next(row for row in context["rows"] if row["action"] == "backfill_operaciones_filtered_country")
    assert backfill_row["user_label"] == "-"
    assert backfill_row["summary_label"] == "Completadas 1 de 4"
    assert backfill_row["failed_items_label"] == "Sin completar: OP-1, OP-2, OP-3"

from datetime import date

import pytest

from apps.dashboard.ganancias_page import build_ganancias_periodos

HASTA = date(2026, 12, 31)


def fila(simbolo, ganancia, estado=""):
    return {"simbolo": simbolo, "ganancia": ganancia, "estado": estado, "inicial": 100, "compras": 0, "ventas": 0,
            "cobros": 0, "final": 100 + ganancia, "pct": ganancia}  # fmt: skip


def ganancias(desde, hasta):
    if desde == date(2026, 12, 1):
        return None
    return {
        "desde": desde, "hasta": hasta, "activos": [fila("A", 50), fila("B", 10, "Vencido"), fila("C", -20)],
        "eeuu": fila("EE.UU.", 5), "compras_de_dolares": ["AL30"], "sin_valuar": [], "sin_explicar": ["C"],
    }  # fmt: skip


def evolucion(**extra):
    total = {"desde": date(2026, 3, 8), "hasta": HASTA, "monto": 100}
    repetido = {"dias": 300, **total}
    sin_posiciones = {"dias": 30, "desde": date(2026, 12, 1), "hasta": HASTA, "monto": 7}
    return {"es_rendimiento": True, "total": total, "periodos": [sin_posiciones, repetido], **extra}


def test_rows_add_up_to_the_total_of_the_page():
    (bloque,) = build_ganancias_periodos(evolucion(), ganancias)

    assert [item["simbolo"] for item in bloque["ganaron"]] == ["A", "B"]
    assert [item["simbolo"] for item in bloque["perdieron"]] == ["C"]
    assert bloque["otros"] == 55
    assert bloque["de_activos"] + bloque["de_eeuu"] + bloque["otros"] == bloque["total"] == 100


@pytest.mark.parametrize("page", [{"tiene_datos": False}, evolucion(es_rendimiento=False)])
def test_without_imported_movements_there_is_nothing_to_measure(page):
    assert build_ganancias_periodos(page, ganancias) == []

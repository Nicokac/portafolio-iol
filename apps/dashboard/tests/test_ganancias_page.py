from datetime import date

import pytest

from apps.dashboard.ganancias_page import build_ganancias_desde_inicio, build_ganancias_periodos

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
    (bloque,) = build_ganancias_periodos(evolucion(), ganancias, lambda desde, hasta: 15)

    assert [item["simbolo"] for item in bloque["ganaron"]] == ["A", "B"]
    assert [item["simbolo"] for item in bloque["perdieron"]] == ["C"]
    assert bloque["otros"] == 40
    assert bloque["de_activos"] + bloque["de_eeuu"] + bloque["intereses"] + bloque["otros"] == bloque["total"] == 100


@pytest.mark.parametrize("page", [{"tiene_datos": False}, evolucion(es_rendimiento=False)])
def test_without_imported_movements_there_is_nothing_to_measure(page):
    assert build_ganancias_periodos(page, ganancias, lambda desde, hasta: None) == []
    assert build_ganancias_desde_inicio(page, lambda hasta: None, lambda desde, hasta: None) is None


def en_unidades(simbolo, pesos, dolares, real):
    return {"simbolo": simbolo, "ganancia": pesos, "ganancia_dolares": dolares, "ganancia_real": real}


def desde_inicio(activos):
    return build_ganancias_desde_inicio(
        {"es_rendimiento": True, "total": {"hasta": HASTA, "final": 900}},
        lambda hasta: {
            "desde": date(2021, 1, 4), "activos": activos, "eeuu": en_unidades("EE.UU.", 5, 1, -1),
            "medir_total": lambda final: {"ganancia": final - 800, "ganancia_dolares": 10, "ganancia_real": -50},
        },
        lambda desde, hasta: 30,
    )  # fmt: skip


def test_since_the_start_ranks_by_what_beat_inflation():
    bloque = desde_inicio([en_unidades("VIEJO", 60, 2, -40), en_unidades("NUEVO", 20, 3, 10)])

    assert [item["simbolo"] for item in bloque["ganaron"]] == ["NUEVO"]
    assert [item["simbolo"] for item in bloque["perdieron"]] == ["VIEJO"]
    assert bloque["otros"] == {"ganancia": 15, "ganancia_dolares": 4, "ganancia_real": -19}


def test_without_inflation_data_it_ranks_by_pesos():
    bloque = desde_inicio([en_unidades("A", 60, 2, None), en_unidades("B", 20, 3, 10)])

    assert [item["simbolo"] for item in bloque["ganaron"]] == ["A", "B"]
    assert bloque["de_activos"]["ganancia_real"] is None
    assert bloque["otros"]["ganancia_real"] is None

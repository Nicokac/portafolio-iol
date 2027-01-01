import pytest

from apps.core.templatetags.planeacion_textos import codigo_claro, variacion


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("block_match:defensive", "Pertenece al bloque sugerido"),
        ("factor_growth_excess", "Exceso de acciones de crecimiento"),
        ("no_baseline", "Sin plan de referencia"),
        ("codigo_desconocido", "codigo desconocido"),
        ("Plan guardado 1", "Plan guardado 1"),
        ("4/5", "4/5"),
        (None, "-"),
        ("", "-"),
    ],
)
def test_codigo_claro(value, expected):
    assert codigo_claro(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.03, "+0,03"), (-0.07, "-0,07"), ("+1.50", "+1,50"), (0, "0,00"), (-0.001, "0,00"), (None, "-"), ("", "-")],
)
def test_variacion(value, expected):
    assert variacion(value) == expected

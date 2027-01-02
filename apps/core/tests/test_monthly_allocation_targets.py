from decimal import Decimal

import pytest

from apps.core.services.fci_classification import is_liquidity_symbol
from apps.core.services.monthly_allocation_rules import boost, build_candidate_map, penalize
from apps.core.services.monthly_allocation_targets import describe_target, split_by_targets
from apps.core.tests.test_monthly_allocation_service import build_service

LABELS = {
    "liquidez": "Liquidez", "usa": "EE.UU. y Europa", "argentina": "Argentina", "emerging": "Mercados emergentes",
}
TARGETS = {"liquidez": 20.0, "usa": 40.0, "argentina": 30.0, "emerging": 10.0}


def _objetivos(total=1000, **actual):
    rows = []
    for key, label in LABELS.items():
        diferencia = actual[key] - TARGETS[key]
        rows.append(
            {
                "key": key,
                "label": label,
                "actual": actual[key],
                "objetivo": TARGETS[key],
                "diferencia": diferencia,
                "monto": abs(diferencia) / 100 * total,
                "estado": "ok" if abs(diferencia) <= 5 else ("sobra" if diferencia > 0 else "falta"),
            }
        )
    return rows


def _plan(capital, objetivos, **kwargs):
    service = build_service(**kwargs)
    service.objetivos_loader = lambda: objetivos
    return service.build_plan(capital)


def test_lo_que_esta_fuera_de_rango_por_falta_se_lleva_todo():
    objetivos = _objetivos(liquidez=8.5, usa=52.0, argentina=31.0, emerging=8.5)

    assert split_by_targets(Decimal(10), objetivos) == {"liquidez": Decimal(10)}


def test_si_alcanza_para_cubrir_la_falta_el_resto_va_a_los_que_tambien_estan_por_debajo():
    objetivos = _objetivos(liquidez=14, usa=46, argentina=30, emerging=10)

    # Con 200 mas, liquidez necesita 100 para llegar a 240; Argentina 60 y emergentes 20 para mantener su objetivo.
    assert split_by_targets(Decimal(200), objetivos) == {"liquidez": 100, "argentina": 75, "emerging": 25}


def test_con_todo_en_rango_se_reparte_segun_lo_que_falta():
    objetivos = _objetivos(liquidez=18, usa=43, argentina=29, emerging=10)

    assert split_by_targets(Decimal(10), objetivos) == {"liquidez": 6, "argentina": 4}


def test_el_reparto_suma_siempre_el_aporte_en_pesos_enteros():
    objetivos = _objetivos(total=777, liquidez=17, usa=39, argentina=34, emerging=10)
    shares = split_by_targets(Decimal(101), objetivos)

    assert sum(shares.values()) == 101
    assert all(share == int(share) for share in shares.values())


def test_sin_cartera_no_hay_reparto_por_objetivos():
    assert split_by_targets(Decimal(100), []) == {}


def test_plan_deja_todo_en_liquidez_y_explica_lo_que_sobra():
    plan = _plan(400000, _objetivos(total=10_000_000, liquidez=8.5, usa=52.0, argentina=31.0, emerging=8.5))

    block = plan["recommended_blocks"][0]
    assert [(item["bucket"], item["suggested_amount"]) for item in plan["recommended_blocks"]] == [
        ("liquidity_ars", 400000)
    ]
    assert block["reason"] == "hoy es el 8,5% de tu patrimonio y tu objetivo es 20%"
    assert block["chosen_by_score"] is False
    assert [item["label"] for item in plan["avoided_blocks"]] == ["EE.UU. y Europa"]
    assert "No suma a EE.UU. y Europa" in plan["explanation"]
    # "Sobra liquidez" no cuenta cuando el objetivo dice que falta.
    assert block["score_breakdown"]["negative_signals"] == []


def test_los_puntos_eligen_solo_dentro_del_grupo():
    plan = _plan(100000, _objetivos(total=10_000_000, liquidez=22, usa=30, argentina=33, emerging=15))

    assert {item["target_group"] for item in plan["recommended_blocks"]} == {"usa"}
    assert sum(item["suggested_amount"] for item in plan["recommended_blocks"]) == 100000
    assert plan["recommended_blocks"][0]["bucket"] == "defensive"
    assert all(item["chosen_by_score"] for item in plan["recommended_blocks"])
    assert sum(item["suggested_pct"] for item in plan["recommended_blocks"]) == pytest.approx(100, abs=0.05)
    assert "tech_growth" in {item["bucket"] for item in plan["avoided_blocks"]}


def test_si_falta_argentina_los_puntos_en_contra_no_la_bloquean():
    plan = _plan(1000, _objetivos(total=100000, liquidez=22, usa=44, argentina=22, emerging=12))

    assert [item["bucket"] for item in plan["recommended_blocks"]] == ["fixed_income_ar"]


def test_el_mismo_motivo_desde_dos_fuentes_cuenta_una_vez_con_el_mayor_peso():
    candidates = build_candidate_map({"defensive": {"label": "Defensivo"}})
    boost(candidates, "defensive", Decimal("1.5"), "menor", signal="stress_fragility_high", source="a")
    boost(candidates, "defensive", Decimal("2"), "mayor", signal="stress_fragility_high", source="b")
    boost(candidates, "defensive", Decimal("1"), "repetido", signal="stress_fragility_high", source="c")
    penalize(candidates, "defensive", Decimal("1"), "en contra", signal="x", source="a")
    penalize(candidates, "defensive", Decimal("3"), "en contra fuerte", signal="x", source="b")

    defensive = candidates["defensive"]
    assert defensive["score"] == Decimal("-1")
    assert defensive["reasons"] == ["mayor", "en contra fuerte"]
    assert defensive["score_breakdown"]["positive_signals"][0]["impact"] == "+2.00"
    assert defensive["score_breakdown"]["negative_signals"][0]["impact"] == "-3.00"


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [("CAUCIÓN COLOCADORA", True), ("PRPEDOB", True), ("ADBAICA", False), ("GD30", False), (None, False)],
)
def test_solo_caucion_y_fondos_de_liquidez_son_liquidez(symbol, expected):
    assert is_liquidity_symbol(symbol) is expected


def test_describe_target_muestra_los_decimales_solo_si_hacen_falta():
    assert describe_target({"actual": 52.04, "objetivo": 40.0}).startswith("hoy es el 52% ")

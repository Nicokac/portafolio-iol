from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from apps.core.models import PortfolioParameters
from apps.dashboard import views
from apps.dashboard.objetivos_page import ObjetivosForm, simular_operacion

TARGETS = {"liquidez": 20, "usa": 40, "argentina": 30, "emerging": 10}
DATOS = {
    "liquidez_target": "25",
    "usa_target": "40",
    "argentina_target": "25",
    "emerging_target": "10",
    "max_single_position": "12",
    "rebalance_threshold": "4",
    "tecnologia_target": "30",
    "indices_target": "20",
    "bonos_target": "0",
    "defensivos_target": "",
}
URL = reverse("dashboard:laboratorio")
KO = {"simbolo": "KO", "etiqueta": "KO", "pais": "USA", "valor": 100.0, "cantidad": 10.0, "precio": 10.0, "acepta_fracciones": False}


def simular(**cambios):
    datos = {
        "posicion": KO,
        "operacion": "compra",
        "importe": 105,
        "distribucion_pais": {"USA": 300.0, "Argentina": 300.0, "China": 100.0},
        "liquidez": 300.0,
        "titulos_eeuu": 0.0,
        "targets": TARGETS,
        "tolerancia": 5,
        "max_posicion": 15,
    }
    return simular_operacion(**{**datos, **cambios})


def test_purchase_moves_liquidity_to_the_asset():
    resultado = simular()

    assert (resultado["unidades"], resultado["monto"]) == (10, 100)  # Unidades enteras.
    assert (resultado["peso_antes"], resultado["peso_despues"]) == (10, 20)
    assert resultado["supera_maximo"]
    assert resultado["liquidez_despues"] == 200
    assert {fila["key"]: (fila["antes"], fila["actual"], fila["estado"]) for fila in resultado["filas"]} == {
        "liquidez": (30, 20, "ok"),
        "usa": (30, 40, "ok"),
        "argentina": (30, 30, "ok"),
        "emerging": (10, 10, "ok"),
    }
    assert (resultado["distancia_antes"], resultado["distancia_despues"], resultado["resultado"]) == (10, 0, "acerca")


def test_sale_returns_money_to_liquidity():
    resultado = simular(operacion="venta", importe=100)

    assert resultado["peso_despues"] == 0
    assert resultado["liquidez_despues"] == 400
    assert resultado["resultado"] == "aleja"


def test_funds_accept_fractions():
    assert simular(posicion={**KO, "acepta_fracciones": True})["unidades"] == 10.5


@pytest.mark.parametrize(
    "cambios, error",
    [
        ({"importe": 301}, "sin_liquidez"),
        ({"importe": 101, "operacion": "venta"}, "sin_tenencia"),
        ({"importe": 9}, "no_alcanza"),
    ],
)
def test_impossible_operations_are_explained(cambios, error):
    assert simular(**cambios)["error"] == error


def test_targets_must_add_up_to_100():
    form = ObjetivosForm({**DATOS, "liquidez_target": "20.5"})

    assert form.non_field_errors() == ["Los cuatro objetivos tienen que sumar 100%. Ahora suman 95,5%."]


def test_sector_targets_cannot_exceed_100():
    assert ObjetivosForm({**DATOS, "indices_target": "70"}).is_valid()
    form = ObjetivosForm({**DATOS, "indices_target": "70.5"})

    assert form.non_field_errors() == ["Los objetivos por sector no pueden sumar más de 100%. Ahora suman 100,5%."]


@pytest.mark.django_db
class TestLaboratorioView:
    @pytest.fixture
    def staff(self, client):
        client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        return client

    def test_saves_all_the_targets(self, staff):
        assert staff.post(URL, DATOS).status_code == 302

        params = PortfolioParameters.objects.get()
        assert params.liquidez_target == 25
        assert (params.max_single_position, params.rebalance_threshold) == (12, 4)
        # Vacio es sin objetivo; cero es un objetivo.
        assert params.get_sector_targets_dict() == {"Tecnologia": 30.0, "ETF core": 20.0, "Bonos": 0.0}

        staff.post(URL, {**DATOS, "max_single_position": "13.5"})
        assert PortfolioParameters.objects.get().max_single_position == Decimal("13.5")

    def test_invalid_targets_are_explained_and_not_saved(self, staff):
        response = staff.post(URL, {**DATOS, "usa_target": "50"})

        assert response.status_code == 400
        assert "Ahora suman 110%" in response.content.decode()
        assert 'value="50"' in response.content.decode()
        assert not PortfolioParameters.objects.exists()

    def test_only_staff_can_save(self, client):
        client.force_login(User.objects.create_user("comun", password="x"))

        assert client.post(URL, DATOS).status_code == 403
        assert "Guardar objetivos" not in client.get(URL).content.decode()
        assert not PortfolioParameters.objects.exists()

    def test_simulation_is_shown_without_saving(self, staff, monkeypatch):
        monkeypatch.setattr(views, "get_posiciones_simulables", lambda: [KO])
        monkeypatch.setattr(views, "simular_operacion_actual", lambda **datos: simular(importe=datos["importe"]))

        content = staff.get(URL, {"operacion": "compra", "simbolo": "KO", "importe": "100"}).content.decode()
        assert "Te acerca a tus objetivos" in content
        assert "Supera tu máximo" in content

        content = staff.get(URL, {"operacion": "compra", "simbolo": "XX", "importe": "-1"}).content.decode()
        assert "simulacion-resultado" not in content
        assert content.count("alert-danger") == 2

"""Planillas inventadas, con el mismo formato que exporta IOL."""
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from apps.operaciones_iol.importacion import PlanillaInvalida, guardar, leer_planilla, separar_nuevos
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, OperacionIOL

PESOS = "Inversion Argentina Pesos"
DOLARES = "Inversion Argentina Dolares"
ENCABEZADO_MOVIMIENTOS = [
    "Nro. de Mov.", "Nro. de Boleto", "Tipo Mov.", "Concert.", "Liquid.", "Est", "Cant. titulos", "Precio",
    "Comis.", "Iva Com.", "Otros Imp.", "Monto", "Observaciones", "Tipo Cuenta",
]  # fmt: skip
ENCABEZADO_OPERACIONES = [
    "Fecha Transacción", "Fecha Liquidación", "Boleto", "Mercado", "Tipo Transacción", "Numero de Cuenta",
    "Descripción", "Especie", "Simbolo", "Cantidad", "Moneda", "Precio Ponderado", "Monto",
]  # fmt: skip


def mov(numero, tipo, monto, *, boleto=0, dia=datetime(2026, 3, 10), cantidad=0, precio=0, cuenta=PESOS, est="Terminada"):
    return [numero, boleto, tipo, dia, dia, est, cantidad, precio, 0, 0, 0, monto, "", cuenta]


MOVIMIENTOS = [
    mov(1, "Depósito de Fondos - Transferencia electrónica - Banco Inventado", 1000),
    mov(2, "Extracción de Fondos - Transferencia electrónica", -50.5, cuenta=DOLARES),
    mov(3, "Transferencia de Titulos IN - (GD30)", 0, cantidad=5),
    mov(4, "Caución", -500),
    mov(4, "Liquidación de Caución", 501),
    mov(5, "Compra(KO)", -2010, boleto=77, cantidad=2, precio=1000),
    mov(6, "Suscripción FCI(FONDO)", 0, boleto=78, cantidad=4, precio=1.1),
    mov(6, "Suscripción FCI(FONDO)", -5.4, boleto=78, cantidad=4, precio=1.1, cuenta=DOLARES),
    mov(7, "Pago de Dividendos(KO US$)", 1.99, cuenta=DOLARES),
    mov(8, "Pago de Dividendos(KO)", -15.5),
    mov(9, "Compra(MCD)", -900, est="Pendiente"),
]
OPERACIONES = [
    [datetime(2026, 3, 10, 14, 5), None, 77, "BCBA", "Compra", 123, "", 1, "KO", 2, "AR$", 1000, 2000],
    [datetime(2026, 3, 10, 18, 0), None, 78, "-", "Suscripción FCI", 123, "", 1, "FONDO", 4.9086, "US$", 1.1, 5.4],
]


def planilla(movimientos=MOVIMIENTOS, operaciones=OPERACIONES, titulo="del periodo 1/3/2026 hasta 31/3/2026"):
    libro = Workbook()
    libro.active.append(["Resumen propio"])
    hoja = libro.create_sheet("Movimientos")
    for fila in [[f"Operaciones Historicas {titulo}"], ENCABEZADO_MOVIMIENTOS, *movimientos]:
        hoja.append(fila)
    hoja = libro.create_sheet("Operaciones")
    for fila in [["Operaciones finalizadas"], ENCABEZADO_OPERACIONES, *operaciones]:
        hoja.append(fila)
    salida = BytesIO()
    libro.save(salida)
    return SimpleUploadedFile("planilla.xlsx", salida.getvalue())


def test_flows_are_classified_without_bank_names():
    datos = leer_planilla(planilla())

    assert [(f["tipo"], f["moneda"], f["monto"], f["simbolo"], f["cantidad"]) for f in datos["flujos"]] == [
        ("aporte", "ARS", "1000.0000", "", None),
        ("retiro", "USD", "50.5000", "", None),
        ("titulos_recibidos", "ARS", None, "GD30", "5.0000"),
    ]
    assert "Inventado" not in str(datos)
    assert datos["ignorados"] == {"Sin terminar": 1}
    assert [(item["numero"], item["tipo"], item["monto"]) for item in datos["cauciones"]] == [
        ("4", "colocacion", "500.0000"),
        ("4", "liquidacion", "501.0000"),
    ]
    assert (datos["desde"], datos["hasta"]) == ("2026-03-01", "2026-03-31")


def test_operations_use_the_detail_sheet_and_the_dollar_row():
    operaciones = {item["numero"]: item for item in leer_planilla(planilla())["operaciones"]}

    assert set(operaciones) == {"5", "6", "7", "8"}
    compra = operaciones["5"]
    assert (compra["tipo"], compra["simbolo"], compra["monto_operado"]) == ("Compra", "KO", "2000.0000")
    assert compra["fecha"].startswith("2026-03-10T14:05")
    fondo = operaciones["6"]
    assert (fondo["moneda"], fondo["mercado"]) == ("dolar_Estadounidense", "BCBA")
    assert (fondo["cantidad_operada"], fondo["monto_operado"]) == ("4.9086", "5.4000")
    assert operaciones["7"]["monto_operado"] == "1.9900"
    assert operaciones["8"]["monto_operado"] is None  # Solo gastos.


def test_covered_period_does_not_reach_the_future():
    datos = leer_planilla(planilla(titulo="del periodo 1/3/2026 hasta 31/12/2099"))

    assert datos["hasta"] == timezone.localdate().isoformat()


@pytest.mark.parametrize(
    "archivo, mensaje",
    [
        (lambda: SimpleUploadedFile("x.xlsx", b"no es una planilla"), "No pude abrir"),
        (lambda: planilla(movimientos=[]), "está vacía"),
    ],
)
def test_invalid_files_explain_the_problem(archivo, mensaje):
    with pytest.raises(PlanillaInvalida, match=mensaje):
        leer_planilla(archivo())


def test_workbook_without_movements_sheet_is_rejected():
    salida = BytesIO()
    Workbook().save(salida)
    with pytest.raises(PlanillaInvalida, match="No encontré la hoja"):
        leer_planilla(SimpleUploadedFile("x.xlsx", salida.getvalue()))


@pytest.mark.django_db
def test_importing_twice_adds_nothing_and_keeps_existing_operations():
    OperacionIOL.objects.create(
        numero="5", fecha_orden=timezone.now(), tipo="Compra", estado="terminada", mercado="BCBA", simbolo="KO",
        modalidad="precio_Mercado", monto_operado=1,
    )  # fmt: skip
    datos = leer_planilla(planilla())

    primera, segunda = guardar(datos), guardar(datos)

    assert (primera.operaciones_nuevas, primera.flujos_nuevos) == (3, 3)
    assert (segunda.operaciones_nuevas, segunda.flujos_nuevos) == (0, 0)
    assert OperacionIOL.objects.get(numero="5").monto_operado == 1
    assert OperacionIOL.objects.get(numero="6").cantidad_operada == Decimal("4.9086")
    assert separar_nuevos(datos) == {"operaciones": [], "flujos": [], "cauciones": []}


@pytest.mark.django_db
class TestImportarView:
    url = "/operaciones/importar/"

    @pytest.fixture
    def staff(self, client):
        client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        return client

    def test_requires_staff(self, client):
        client.force_login(User.objects.create_user("comun", password="x"))
        assert client.get(self.url).status_code == 403
        assert client.post(self.url, {"archivo": planilla()}).status_code == 403

    def test_preview_saves_nothing_until_confirmed(self, staff):
        response = staff.post(self.url, {"archivo": planilla()})

        assert response.status_code == 200
        assert "Todavía no se guardó nada" in response.content.decode()
        assert not FlujoExterno.objects.exists()

        response = staff.post(self.url, {"accion": "confirmar"})

        assert response.url == reverse("dashboard:analisis")
        assert FlujoExterno.objects.count() == 3
        assert ImportacionMovimientos.objects.get().hasta == date(2026, 3, 31)

        staff.post(self.url, {"accion": "confirmar"})  # Un doble clic no vuelve a importar.
        assert ImportacionMovimientos.objects.count() == 1

    def test_cancel_discards_the_preview(self, staff):
        staff.post(self.url, {"archivo": planilla()})
        staff.post(self.url, {"accion": "cancelar"})
        staff.post(self.url, {"accion": "confirmar"})

        assert not ImportacionMovimientos.objects.exists()

    def test_invalid_file_shows_the_error(self, staff):
        response = staff.post(self.url, {"archivo": SimpleUploadedFile("x.xlsx", b"nada")})

        assert response.status_code == 400
        assert "No pude abrir el archivo" in response.content.decode()

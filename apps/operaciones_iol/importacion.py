"""Importa la planilla de movimientos y operaciones que se descarga de IOL.

`leer_planilla` no toca la base: devuelve datos serializables para la vista previa. `guardar` crea solo
lo que falta; en una operacion que ya existe solo completa los gastos, si no los tenia.
"""
from __future__ import annotations

import re
import unicodedata
import zipfile
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Dict, List

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException

from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, MovimientoCaucion, OperacionIOL

TAMANO_MAXIMO = 10 * 1024 * 1024
# Un .xlsx es un zip: se limita tambien lo que ocupa descomprimido.
TAMANO_MAXIMO_DESCOMPRIMIDO = 300 * 1024 * 1024
FILAS_HASTA_ENCABEZADO = 10

COLUMNAS_MOVIMIENTOS = {"nro. de mov.", "nro. de boleto", "tipo mov.", "concert.", "liquid.", "est", "monto", "tipo cuenta"}
COLUMNAS_OPERACIONES = {"boleto", "fecha transaccion", "mercado", "cantidad", "precio ponderado", "monto"}

_PERIODO = re.compile(r"(\d{1,2}/\d{1,2}/\d{4}) hasta (\d{1,2}/\d{1,2}/\d{4})")
_TIPO_Y_SIMBOLO = re.compile(r"^(?P<tipo>.+?)\s*\((?P<simbolo>[^()]+)\)$")
_FLUJOS = (
    ("deposito de fondos", FlujoExterno.Tipo.APORTE),
    ("extraccion de fondos", FlujoExterno.Tipo.RETIRO),
    ("transferencia de titulos in", FlujoExterno.Tipo.TITULOS_RECIBIDOS),
    ("transferencia de titulos out", FlujoExterno.Tipo.TITULOS_ENVIADOS),
)
_TITULOS = {FlujoExterno.Tipo.TITULOS_RECIBIDOS, FlujoExterno.Tipo.TITULOS_ENVIADOS}
_COMPRA_VENTA = {"compra", "venta", "suscripcion fci", "suscripcion primaria", "rescate fci"}
_GASTOS = ("aranceles_ars", "aranceles_usd")
_COLUMNAS_GASTOS = ("comis.", "iva com.", "otros imp.")
_CAUCIONES = (
    ("liquidacion de caucion", MovimientoCaucion.Tipo.LIQUIDACION),
    ("caucion", MovimientoCaucion.Tipo.COLOCACION),
)


class PlanillaInvalida(Exception):
    """El mensaje se muestra tal cual en pantalla."""


def leer_planilla(archivo) -> Dict:
    """Devuelve `{desde, hasta, operaciones, flujos, cauciones, ignorados}`, listo para guardar en la sesion."""
    movimientos, operaciones = _leer_hojas(archivo)
    if movimientos is None:
        raise PlanillaInvalida(
            "No encontré la hoja de movimientos. Tiene que tener las columnas de IOL: "
            "Nro. de Mov., Tipo Mov., Concert., Monto y Tipo Cuenta."
        )
    titulo, filas = movimientos
    boletos = {}
    for fila in operaciones[1] if operaciones else []:
        boleto = _numero(fila["boleto"])
        if boleto:
            boletos.setdefault(boleto, fila)

    resultado_operaciones, gastos, flujos, cauciones, ignorados, fechas = {}, {}, {}, {}, {}, []
    for fila in filas:
        numero, fecha = _numero(fila["nro. de mov."]), _fecha(fila["concert."])
        if not numero or not fecha:
            continue
        fechas.append(fecha.date())
        texto = str(fila["tipo mov."] or "").strip()
        if _normalizar(fila["est"]) != "terminada":
            _contar(ignorados, "Sin terminar")
            continue
        flujo = _armar_flujo(numero, fecha, texto, fila)
        if flujo:
            flujos.setdefault((numero, flujo["tipo"], flujo["moneda"]), flujo)
            continue
        caucion = _armar_caucion(numero, fecha, texto, fila)
        if caucion:
            cauciones.setdefault((numero, caucion["tipo"]), caucion)
            continue
        operacion = _armar_operacion(numero, fecha, texto, fila, boletos)
        if not operacion:
            _contar(ignorados, re.split(r"\s*[(]| - ", texto)[0] or "Sin tipo")
            continue
        gasto = _leer_gasto(operacion, fila, boletos)
        if gasto is not None:
            gastos.setdefault(numero, {}).setdefault("USD" if _es_dolar(fila) else "ARS", gasto)
        # En las operaciones en dolares IOL agrega una fila en pesos con el mismo numero, solo por los gastos.
        anterior = resultado_operaciones.get(numero)
        if anterior is None or (_es_dolar(fila) and operacion["monto_operado"]):
            resultado_operaciones[numero] = operacion
    if not fechas:
        raise PlanillaInvalida("La hoja de movimientos está vacía.")

    for numero, operacion in resultado_operaciones.items():
        por_moneda = gastos.get(numero)
        operacion["aranceles_ars"] = f"{por_moneda.get('ARS', 0):.4f}" if por_moneda else None
        operacion["aranceles_usd"] = f"{por_moneda.get('USD', 0):.4f}" if por_moneda else None

    desde, hasta = _periodo(titulo, fechas)
    return {
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "operaciones": list(resultado_operaciones.values()),
        "flujos": list(flujos.values()),
        "cauciones": list(cauciones.values()),
        "ignorados": ignorados,
    }


def separar_nuevos(datos: Dict) -> Dict:
    """Lo que todavia no esta en la base. `gastos` y `titulos` completan operaciones guardadas que no los tenian."""
    numeros = [operacion["numero"] for operacion in datos["operaciones"]]
    guardadas = OperacionIOL.objects.filter(numero__in=numeros)
    existentes = set(guardadas.values_list("numero", flat=True))
    sin_gastos = set(
        guardadas.filter(aranceles_ars__isnull=True, aranceles_usd__isnull=True).values_list("numero", flat=True)
    )
    sin_titulos = set(
        guardadas.filter(tipo__istartswith="pago", cantidad_operada__isnull=True).values_list("numero", flat=True)
    )
    flujos_existentes = set(FlujoExterno.objects.values_list("numero", "tipo", "moneda"))
    cauciones_existentes = set(MovimientoCaucion.objects.values_list("numero", "tipo"))
    return {
        "operaciones": [item for item in datos["operaciones"] if item["numero"] not in existentes],
        "gastos": {
            item["numero"]: {campo: item[campo] for campo in _GASTOS}
            for item in datos["operaciones"]
            if item["numero"] in sin_gastos and item.get("aranceles_ars") is not None
        },
        "titulos": {
            item["numero"]: item["cantidad_operada"]
            for item in datos["operaciones"]
            if item["numero"] in sin_titulos and item["cantidad_operada"] is not None
        },
        "flujos": [
            item for item in datos["flujos"] if (item["numero"], item["tipo"], item["moneda"]) not in flujos_existentes
        ],
        "cauciones": [
            item for item in datos["cauciones"] if (item["numero"], item["tipo"]) not in cauciones_existentes
        ],
    }


def armar_vista_previa(datos: Dict) -> Dict:
    nuevos = separar_nuevos(datos)
    por_tipo: Dict[str, int] = {}
    for operacion in nuevos["operaciones"]:
        _contar(por_tipo, operacion["tipo"])
    flujos = [
        {**flujo, "fecha": date.fromisoformat(flujo["fecha"]), "etiqueta": FlujoExterno.Tipo(flujo["tipo"]).label}
        for flujo in sorted(nuevos["flujos"], key=lambda item: item["fecha"], reverse=True)
    ]
    return {
        "desde": date.fromisoformat(datos["desde"]),
        "hasta": date.fromisoformat(datos["hasta"]),
        "flujos": flujos,
        "flujos_repetidos": len(datos["flujos"]) - len(flujos),
        "cauciones": len(nuevos["cauciones"]),
        "cauciones_repetidas": len(datos["cauciones"]) - len(nuevos["cauciones"]),
        "operaciones": len(nuevos["operaciones"]),
        "gastos": len(nuevos["gastos"]),
        "titulos": len(nuevos["titulos"]),
        "operaciones_repetidas": len(datos["operaciones"]) - len(nuevos["operaciones"]),
        "operaciones_por_tipo": sorted(por_tipo.items(), key=lambda item: -item[1]),
        "ignorados": sorted(datos["ignorados"].items(), key=lambda item: -item[1]),
    }


@transaction.atomic
def guardar(datos: Dict) -> ImportacionMovimientos:
    nuevos = separar_nuevos(datos)
    OperacionIOL.objects.bulk_create([_operacion_desde_datos(item) for item in nuevos["operaciones"]])
    _completar_gastos(nuevos["gastos"])
    _completar_titulos(nuevos["titulos"])
    FlujoExterno.objects.bulk_create([FlujoExterno(**item) for item in nuevos["flujos"]])
    MovimientoCaucion.objects.bulk_create([MovimientoCaucion(**item) for item in nuevos["cauciones"]])
    importacion = ImportacionMovimientos.objects.create(
        desde=datos["desde"],
        hasta=datos["hasta"],
        operaciones_nuevas=len(nuevos["operaciones"]),
        flujos_nuevos=len(nuevos["flujos"]),
        con_cauciones=True,
    )
    importacion.gastos_completados = len(nuevos["gastos"])
    importacion.titulos_completados = len(nuevos["titulos"])
    return importacion


def _completar_gastos(gastos: Dict[str, Dict]) -> None:
    operaciones = list(OperacionIOL.objects.filter(numero__in=gastos))
    for operacion in operaciones:
        for campo in _GASTOS:
            setattr(operacion, campo, Decimal(gastos[operacion.numero][campo]))
    OperacionIOL.objects.bulk_update(operaciones, _GASTOS, batch_size=200)


def _completar_titulos(titulos: Dict[str, str]) -> None:
    operaciones = list(OperacionIOL.objects.filter(numero__in=titulos))
    for operacion in operaciones:
        operacion.cantidad_operada = Decimal(titulos[operacion.numero])
    OperacionIOL.objects.bulk_update(operaciones, ["cantidad_operada"], batch_size=200)


def _leer_hojas(archivo):
    if archivo.size > TAMANO_MAXIMO:
        raise PlanillaInvalida("El archivo supera los 10 MB.")
    try:
        with zipfile.ZipFile(archivo) as contenido:
            if sum(item.file_size for item in contenido.infolist()) > TAMANO_MAXIMO_DESCOMPRIMIDO:
                raise PlanillaInvalida("El archivo es demasiado grande.")
        archivo.seek(0)
        libro = load_workbook(archivo, read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ValueError, OSError) as error:
        raise PlanillaInvalida("No pude abrir el archivo. Tiene que ser una planilla .xlsx.") from error

    try:
        movimientos = operaciones = None
        for hoja in libro.worksheets:
            tabla = _leer_tabla(hoja, movimientos is None, operaciones is None)
            if tabla and tabla[0] == "movimientos":
                movimientos = tabla[1:]
            elif tabla:
                operaciones = tabla[1:]
            if movimientos and operaciones:
                break
        return movimientos, operaciones
    finally:
        libro.close()


def _leer_tabla(hoja, busca_movimientos: bool, busca_operaciones: bool):
    """Reconoce la hoja por sus columnas: el nombre cambia segun como se exporto."""
    titulo = ""
    filas = hoja.iter_rows(values_only=True)
    for _, fila in zip(range(FILAS_HASTA_ENCABEZADO), filas):
        columnas = [_normalizar(valor) for valor in fila]
        presentes = set(columnas)
        if busca_movimientos and COLUMNAS_MOVIMIENTOS <= presentes:
            nombre = "movimientos"
        elif busca_operaciones and COLUMNAS_OPERACIONES <= presentes:
            nombre = "operaciones"
        else:
            titulo = f"{titulo} {' '.join(str(valor) for valor in fila if valor)}"
            continue
        return nombre, titulo, [dict(zip(columnas, valores)) for valores in filas if any(valores)]
    return None


def _armar_flujo(numero: str, fecha: datetime, texto: str, fila: Dict) -> Dict | None:
    normalizado = _normalizar(texto)
    tipo = next((tipo for prefijo, tipo in _FLUJOS if normalizado.startswith(prefijo)), None)
    if tipo is None:
        return None
    es_titulo = tipo in _TITULOS
    simbolo = re.search(r"\(([^()]+)\)\s*$", texto) if es_titulo else None
    return {
        "numero": numero,
        "tipo": str(tipo),
        "fecha": fecha.date().isoformat(),
        "moneda": "USD" if _es_dolar(fila) else "ARS",
        "monto": None if es_titulo else _decimal(fila["monto"]),
        "simbolo": simbolo[1].strip().upper()[:20] if simbolo else "",
        "cantidad": _decimal(fila.get("cant. titulos")) if es_titulo else None,
    }


def _armar_caucion(numero: str, fecha: datetime, texto: str, fila: Dict) -> Dict | None:
    normalizado, monto = _normalizar(texto), _decimal(fila["monto"])
    tipo = next((tipo for prefijo, tipo in _CAUCIONES if normalizado.startswith(prefijo)), None)
    if tipo is None or monto is None:
        return None
    return {
        "numero": numero,
        "tipo": str(tipo),
        "fecha": fecha.date().isoformat(),
        "moneda": "USD" if _es_dolar(fila) else "ARS",
        "monto": monto,
    }


def _armar_operacion(numero: str, fecha: datetime, texto: str, fila: Dict, boletos: Dict) -> Dict | None:
    partes = _TIPO_Y_SIMBOLO.match(texto)
    if not partes:
        return None
    tipo = _normalizar(partes["tipo"])
    es_compra_venta = tipo in _COMPRA_VENTA
    if not es_compra_venta and not tipo.startswith("pago de "):
        return None

    detalle = boletos.get(_numero(fila["nro. de boleto"]), {}) if es_compra_venta else {}
    momento = _fecha(detalle.get("fecha transaccion")) or datetime.combine(fecha.date(), time(12))
    mercado = str(detalle.get("mercado") or "").strip()
    if mercado in {"", "-"}:
        es_cuenta_exterior = not detalle and "estados unidos" in _normalizar(fila["tipo cuenta"])
        mercado = "NYSE" if es_cuenta_exterior else "BCBA"
    liquidacion = _fecha(fila["liquid."])
    inmediata = not liquidacion or liquidacion.date() <= fecha.date() or not es_compra_venta
    monto = _decimal(detalle.get("monto")) or _decimal(fila["monto"])
    if not es_compra_venta and _es_negativo(fila["monto"]):
        monto = None  # Solo los gastos del pago: el cobro esta en otra fila.
    if es_compra_venta:
        cantidad = _decimal(detalle.get("cantidad")) or _decimal(fila.get("cant. titulos"))
    else:
        cantidad = _leer_titulos_recibidos(fila)
    return {
        "numero": numero,
        "tipo": partes["tipo"].strip()[:50],
        "simbolo": partes["simbolo"].strip().upper()[:20],
        "fecha": timezone.make_aware(momento).isoformat(),
        "mercado": mercado[:50],
        "moneda": "dolar_Estadounidense" if _es_dolar(fila) else "peso_Argentino",
        "plazo": "inmediata" if inmediata else "a24horas",
        "cantidad_operada": cantidad,
        # IOL redondea el precio de los fondos en la hoja de operaciones.
        "precio_operado": (_decimal(fila.get("precio")) or _decimal(detalle.get("precio ponderado")))
        if es_compra_venta
        else None,
        "monto_operado": monto if monto and Decimal(monto) else None,
    }


def _leer_titulos_recibidos(fila: Dict) -> str | None:
    """Un split o un dividendo en titulos llega como un pago sin plata. En negativo es el bono que vencio."""
    cantidad, monto = _a_decimal(fila.get("cant. titulos")), _a_decimal(fila["monto"])
    return _decimal(cantidad) if cantidad and cantidad > 0 and not monto else None


def _leer_gasto(operacion: Dict, fila: Dict, boletos: Dict) -> Decimal | None:
    """Comision, IVA y derechos que no estan dentro del monto. None si la operacion no los lleva o no se saben."""
    if any(columna not in fila for columna in _COLUMNAS_GASTOS):
        return None
    gasto = sum((abs(_a_decimal(fila[columna]) or 0) for columna in _COLUMNAS_GASTOS), Decimal(0))
    tipo = _normalizar(operacion["tipo"])
    if tipo.startswith("pago de "):
        # Un cobro llega con los gastos ya restados, salvo que la fila sea solo del gasto.
        return gasto if gasto and _es_negativo(fila["monto"]) else None
    if tipo not in {"compra", "venta", "suscripcion primaria"}:
        return None
    # Sin la hoja de operaciones, el monto es el que salio de la cuenta: ya los incluye.
    return gasto if _decimal(boletos.get(_numero(fila["nro. de boleto"]), {}).get("monto")) else Decimal(0)


def _operacion_desde_datos(datos: Dict) -> OperacionIOL:
    campos = dict(datos)
    fecha = parse_datetime(campos.pop("fecha"))
    return OperacionIOL(
        **campos,
        fecha_orden=fecha,
        fecha_alta=fecha,
        fecha_operada=fecha,
        estado="terminada",
        estado_actual="terminada",
    )


def _periodo(titulo: str, fechas: List[date]) -> tuple[date, date]:
    desde, hasta = min(fechas), max(fechas)
    encontrado = _PERIODO.search(titulo)
    if encontrado:
        desde = min(desde, _fecha(encontrado[1]).date())
        hasta = max(hasta, _fecha(encontrado[2]).date())
    # El titulo puede terminar en el futuro: lo que todavia no paso no esta cubierto.
    return desde, max(desde, min(hasta, timezone.localdate()))


def _contar(contador: Dict[str, int], clave: str) -> None:
    contador[clave] = contador.get(clave, 0) + 1


def _es_dolar(fila: Dict) -> bool:
    return "dolar" in _normalizar(fila["tipo cuenta"])


def _normalizar(valor) -> str:
    texto = unicodedata.normalize("NFKD", str(valor if valor is not None else "").strip().lower())
    return " ".join("".join(letra for letra in texto if not unicodedata.combining(letra)).split())


def _numero(valor) -> str:
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor if valor is not None else "").strip()
    return "" if texto in {"", "0"} or len(texto) > 50 else texto


def _fecha(valor) -> datetime | None:
    if isinstance(valor, datetime):
        return valor
    if isinstance(valor, date):
        return datetime.combine(valor, time())
    if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor > 0:
        convertido = from_excel(valor)
        return convertido if isinstance(convertido, datetime) else None
    for formato in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(str(valor or "").strip(), formato)
        except ValueError:
            continue
    return None


def _a_decimal(valor) -> Decimal | None:
    texto = str(valor if valor is not None else "").strip()
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = Decimal(texto)
    except InvalidOperation:
        return None
    return numero if numero.is_finite() else None


def _es_negativo(valor) -> bool:
    numero = _a_decimal(valor)
    return numero is not None and numero < 0


def _decimal(valor) -> str | None:
    """Valor absoluto: el tipo de movimiento ya dice si entra o sale."""
    numero = _a_decimal(valor)
    return None if numero is None else f"{abs(numero):.4f}"

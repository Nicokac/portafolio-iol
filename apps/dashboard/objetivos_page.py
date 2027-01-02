"""Datos de Objetivos y simulador: editar los objetivos y probar una operacion sin ejecutarla."""
from decimal import Decimal
from math import floor
from typing import Dict, List

from django import forms

from apps.dashboard.strategy_summary import DEVELOPED_LABEL, build_objetivos

CAMPOS_OBJETIVO = ("liquidez_target", "usa_target", "argentina_target", "emerging_target")
CAMPOS_SECTOR = ("tecnologia_target", "indices_target", "bonos_target", "defensivos_target")


def _campo_porcentaje(label: str, *, required: bool = True) -> forms.DecimalField:
    widget = forms.NumberInput(attrs={"class": "form-control", "step": "0.01"})
    return forms.DecimalField(
        label=label, required=required, min_value=0, max_value=100, max_digits=5, decimal_places=2, widget=widget
    )


def _formatear(numero: Decimal) -> str:
    return f"{numero.normalize():f}".replace(".", ",")


class ObjetivosForm(forms.Form):
    liquidez_target = _campo_porcentaje("Liquidez")
    usa_target = _campo_porcentaje(DEVELOPED_LABEL)
    argentina_target = _campo_porcentaje("Argentina")
    emerging_target = _campo_porcentaje("Mercados emergentes")
    max_single_position = _campo_porcentaje("Máximo por posición")
    rebalance_threshold = _campo_porcentaje("Tolerancia")
    tecnologia_target = _campo_porcentaje("Tecnología", required=False)
    indices_target = _campo_porcentaje("Fondos de índice", required=False)
    bonos_target = _campo_porcentaje("Bonos", required=False)
    defensivos_target = _campo_porcentaje("Defensivos", required=False)

    def clean(self):
        datos = super().clean()
        if all(datos.get(campo) is not None for campo in CAMPOS_OBJETIVO):
            suma = sum(datos[campo] for campo in CAMPOS_OBJETIVO)
            if suma != Decimal("100"):
                self.add_error(
                    None, f"Los cuatro objetivos tienen que sumar 100%. Ahora suman {_formatear(suma)}%."
                )
        suma_sectores = sum((datos.get(campo) or Decimal("0") for campo in CAMPOS_SECTOR), Decimal("0"))
        if suma_sectores > 100:
            self.add_error(
                None,
                f"Los objetivos por sector no pueden sumar más de 100%. Ahora suman {_formatear(suma_sectores)}%.",
            )
        return datos

    def campos_cartera(self) -> list:
        return [campo for campo in self if campo.name not in CAMPOS_SECTOR]

    def campos_sector(self) -> list:
        return [self[nombre] for nombre in CAMPOS_SECTOR]


class SimulacionForm(forms.Form):
    operacion = forms.ChoiceField(
        label="Operación",
        choices=[("compra", "Comprar"), ("venta", "Vender")],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    simbolo = forms.ChoiceField(label="Activo", widget=forms.Select(attrs={"class": "form-select"}))
    importe = forms.DecimalField(
        label="Importe ($)",
        min_value=1,
        max_digits=14,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "1"}),
    )

    def __init__(self, *args, posiciones: List[Dict], **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["simbolo"].choices = [
            (posicion["simbolo"], posicion["etiqueta"])
            for posicion in sorted(posiciones, key=lambda item: item["simbolo"])
        ]


def build_posiciones_simulables(inversion: List[Dict]) -> List[Dict]:
    """Activos propios con cantidad y precio. La caucion y los fondos de liquidez ya son liquidez."""
    posiciones = []
    for item in inversion:
        activo = item["activo"]
        cantidad, valor = float(activo.cantidad or 0), float(activo.valorizado or 0)
        if cantidad <= 0 or valor <= 0:
            continue
        posiciones.append(
            {
                "simbolo": activo.simbolo,
                "etiqueta": f"{activo.simbolo} - {activo.descripcion}"[:60],
                "pais": item["pais_exposicion"],
                "valor": valor,
                "cantidad": cantidad,
                # Ya en pesos y por unidad, tambien para bonos y posiciones en dolares.
                "precio": valor / cantidad,
                "acepta_fracciones": item["tipo_traducido"] == "FCI",
            }
        )
    return posiciones


def simular_operacion(
    *,
    posicion: Dict,
    operacion: str,
    importe: float,
    distribucion_pais: Dict[str, float],
    liquidez: float,
    titulos_eeuu: float,
    targets: Dict[str, float],
    tolerancia: float,
    max_posicion: float,
) -> Dict:
    """Compara la cartera antes y despues. Comprar sale de la liquidez y vender la aumenta: el total no cambia."""
    precio = posicion["precio"]
    es_compra = operacion == "compra"
    if es_compra and importe > liquidez:
        return {"error": "sin_liquidez", "disponible": liquidez}
    if not es_compra and importe > posicion["valor"]:
        return {"error": "sin_tenencia", "disponible": posicion["valor"]}
    # El margen evita perder una unidad por redondeo al vender todo.
    unidades = importe / precio if posicion["acepta_fracciones"] else floor(importe / precio + 1e-6)
    if unidades <= 0:
        return {"error": "no_alcanza", "precio": precio}

    monto = unidades * precio
    cambio = monto if es_compra else -monto
    pais = posicion["pais"]

    def objetivos(distribucion: Dict[str, float], liquidez_total: float) -> List[Dict]:
        return build_objetivos(
            distribucion_pais=distribucion,
            liquidez=liquidez_total,
            titulos_eeuu=titulos_eeuu,
            targets=targets,
            tolerancia=tolerancia,
        )

    antes = objetivos(distribucion_pais, liquidez)
    despues = objetivos(
        {**distribucion_pais, pais: float(distribucion_pais.get(pais, 0)) + cambio}, liquidez - cambio
    )
    total = sum(float(valor) for valor in distribucion_pais.values()) + liquidez + titulos_eeuu
    peso_antes, peso_despues = posicion["valor"] / total * 100, (posicion["valor"] + cambio) / total * 100
    distancia_antes, distancia_despues = _distancia(antes), _distancia(despues)
    diferencia = distancia_despues - distancia_antes
    return {
        "es_compra": es_compra,
        "simbolo": posicion["simbolo"],
        "unidades": unidades,
        "precio": precio,
        "monto": monto,
        "peso_antes": peso_antes,
        "peso_despues": peso_despues,
        "max_posicion": max_posicion,
        "supera_maximo": peso_despues > max_posicion,
        "filas": [{**fila, "antes": previa["actual"]} for previa, fila in zip(antes, despues)],
        "liquidez_despues": liquidez - cambio,
        "distancia_antes": distancia_antes,
        "distancia_despues": distancia_despues,
        "resultado": "igual" if abs(diferencia) < 0.05 else "aleja" if diferencia > 0 else "acerca",
    }


def _distancia(objetivos: List[Dict]) -> float:
    """Parte del patrimonio que habria que mover para cumplir todos los objetivos."""
    return sum(abs(fila["diferencia"]) for fila in objetivos) / 2

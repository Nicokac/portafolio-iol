"""Composicion y desvios de Estrategia, medidos sobre todo el patrimonio."""
from typing import Dict, List

from apps.dashboard.historical_rebalance import mapear_sector_a_categoria
from apps.dashboard.portfolio_distribution import DEVELOPED_COUNTRIES, EMERGING_COUNTRIES

LIQUIDITY_LABEL = "Liquidez"
DEVELOPED_LABEL = "EE.UU. y Europa"
US_ACCOUNT_LABEL = "Cuenta de EE.UU. (sin detalle)"
OTHERS_LABEL = "Otros"
UNCLASSIFIED_COUNTRY = "Sin clasificar"

COUNTRY_LABELS = {"USA": "Estados Unidos", "EM": "Emergentes", "Latam": "Latinoamérica"}
TYPE_LABELS = {
    "Equity": "Acciones y CEDEARs",
    "Bond": "Bonos",
    "FCI": "Fondos comunes (FCI)",
    "ETF": "Fondos de índice (ETF)",
    "Cash": LIQUIDITY_LABEL,
    "Hard Assets": "Activos reales",
}
SECTOR_LABELS = {
    "FCI": "Fondos comunes (FCI)",
    "CER": "Bonos CER",
    "Soberano": "Bonos soberanos",
    "Corporativo": "Bonos corporativos",
    "Índice": "Fondos de índice",
}
SECTOR_CATEGORY_LABELS = {"ETF core": "Fondos de índice", "Tecnologia": "Tecnología"}

FRAGILITY_HIGH = 60
FRAGILITY_MEDIUM = 30


def build_composicion(
    *,
    distribucion_sector: Dict[str, float],
    distribucion_pais: Dict[str, float],
    distribucion_tipo: Dict[str, float],
    liquidez: float,
    titulos_eeuu: float,
    max_sectores: int = 8,
) -> Dict[str, List[Dict]]:
    """Las tres tablas parten de lo invertido y suman liquidez y cuenta de EE.UU.: comparten el total."""
    sectores: Dict[str, float] = {}
    for sector, valor in distribucion_sector.items():
        # "Tecnología / Semiconductores" cuenta dentro de "Tecnología".
        label = str(sector).split(" / ", 1)[0]
        label = SECTOR_LABELS.get(label, label)
        sectores[label] = sectores.get(label, 0.0) + float(valor)
    paises = {COUNTRY_LABELS.get(pais, pais): float(valor) for pais, valor in distribucion_pais.items()}
    tipos: Dict[str, float] = {}
    for tipo, valor in distribucion_tipo.items():
        label = TYPE_LABELS.get(tipo, tipo)
        tipos[label] = tipos.get(label, 0.0) + float(valor)

    for tabla in (sectores, paises, tipos):
        tabla[LIQUIDITY_LABEL] = tabla.get(LIQUIDITY_LABEL, 0.0) + liquidez
    if titulos_eeuu:
        sectores[US_ACCOUNT_LABEL] = titulos_eeuu
        tipos[US_ACCOUNT_LABEL] = titulos_eeuu
        paises["Estados Unidos"] = paises.get("Estados Unidos", 0.0) + titulos_eeuu

    return {
        "sector": _to_rows(sectores, limit=max_sectores),
        "pais": _to_rows(paises),
        "tipo": _to_rows(tipos),
    }


def _to_rows(distribucion: Dict[str, float], *, limit: int | None = None) -> List[Dict]:
    total = sum(distribucion.values())
    if total <= 0:
        return []
    rows = [
        {"label": label, "pct": valor / total * 100}
        for label, valor in sorted(distribucion.items(), key=lambda item: -item[1])
        if valor > 0
    ]
    if limit and len(rows) > limit + 1:
        resto = rows[limit:]
        rows = rows[:limit] + [
            {"label": f"{OTHERS_LABEL} ({len(resto)})", "pct": sum(row["pct"] for row in resto)}
        ]
    return rows


def build_objetivos(
    *,
    distribucion_pais: Dict[str, float],
    liquidez: float,
    titulos_eeuu: float,
    targets: Dict[str, float],
    tolerancia: float,
) -> List[Dict]:
    """Compara el patrimonio con los objetivos de Planeación. `diferencia` es lo que sobra (+) o falta (-)."""
    total = sum(float(valor) for valor in distribucion_pais.values()) + liquidez + titulos_eeuu
    if total <= 0:
        return []
    montos = {
        "liquidez": liquidez,
        "usa": sum(float(distribucion_pais.get(pais, 0.0)) for pais in DEVELOPED_COUNTRIES) + titulos_eeuu,
        "argentina": float(distribucion_pais.get("Argentina", 0.0)),
        "emerging": sum(float(distribucion_pais.get(pais, 0.0)) for pais in EMERGING_COUNTRIES),
    }
    labels = {
        "liquidez": LIQUIDITY_LABEL,
        "usa": DEVELOPED_LABEL,
        "argentina": "Argentina",
        "emerging": "Mercados emergentes",
    }
    rows = []
    for key, label in labels.items():
        actual = montos[key] / total * 100
        diferencia = actual - targets[key]
        rows.append(
            {
                "key": key,
                "label": label,
                "actual": actual,
                "objetivo": targets[key],
                "diferencia": diferencia,
                "monto": abs(diferencia) / 100 * total,
                "estado": _estado(diferencia, tolerancia),
            }
        )
    return rows


def build_objetivos_tras_aporte(
    *,
    compras: List[Dict],
    aporte: float,
    paises: Dict[str, str],
    distribucion_pais: Dict[str, float],
    liquidez: float,
    titulos_eeuu: float,
    targets: Dict[str, float],
    tolerancia: float,
) -> List[Dict]:
    """Objetivos con el aporte ya sumado: las compras, al pais de cada activo; el resto, a la liquidez.

    `antes` es el porcentaje de hoy y `se_acerca` dice si la distancia al objetivo baja.
    """
    comun = {"titulos_eeuu": titulos_eeuu, "targets": targets, "tolerancia": tolerancia}
    antes = {
        fila["key"]: fila for fila in build_objetivos(distribucion_pais=distribucion_pais, liquidez=liquidez, **comun)
    }
    if not antes or aporte <= 0:
        return []
    distribucion = dict(distribucion_pais)
    comprado = 0.0
    for compra in compras:
        pais = paises.get(compra["symbol"], UNCLASSIFIED_COUNTRY)
        distribucion[pais] = float(distribucion.get(pais, 0.0)) + float(compra["amount"])
        comprado += float(compra["amount"])
    despues = build_objetivos(
        distribucion_pais=distribucion, liquidez=liquidez + max(aporte - comprado, 0.0), **comun
    )
    return [
        {
            **fila,
            "antes": antes[fila["key"]]["actual"],
            "se_acerca": abs(fila["diferencia"]) < abs(antes[fila["key"]]["diferencia"]),
        }
        for fila in despues
    ]


def _estado(diferencia: float, tolerancia: float) -> str:
    if abs(diferencia) <= tolerancia:
        return "ok"
    return "sobra" if diferencia > 0 else "falta"


def build_objetivos_sector(
    *, distribucion_sector: Dict[str, float], targets: Dict[str, float], tolerancia: float
) -> Dict:
    """Compara lo invertido con los objetivos por sector. Lo que no tiene objetivo se informa aparte."""
    total = sum(float(valor) for valor in distribucion_sector.values())
    if total <= 0:
        return {"filas": [], "sin_objetivo_pct": 0.0, "sin_objetivo": []}
    montos: Dict[str, float] = {}
    for sector, valor in distribucion_sector.items():
        categoria = mapear_sector_a_categoria(sector)
        montos[categoria] = montos.get(categoria, 0.0) + float(valor)
    filas = []
    for categoria, objetivo in targets.items():
        actual = montos.pop(categoria, 0.0) / total * 100
        diferencia = actual - objetivo
        filas.append(
            {
                "label": SECTOR_CATEGORY_LABELS.get(categoria, categoria),
                "actual": actual,
                "objetivo": objetivo,
                "monto": abs(diferencia) / 100 * total,
                "estado": _estado(diferencia, tolerancia),
            }
        )
    mayores = sorted(montos, key=lambda categoria: -montos[categoria])[:3]
    return {
        "filas": filas,
        "sin_objetivo_pct": sum(montos.values()) / total * 100,
        "sin_objetivo": [
            SECTOR_CATEGORY_LABELS.get(categoria, SECTOR_LABELS.get(categoria, categoria)) for categoria in mayores
        ],
    }


def get_fragility_level(score: float | None) -> str | None:
    if score is None:
        return None
    if score >= FRAGILITY_HIGH:
        return "Alta"
    return "Media" if score >= FRAGILITY_MEDIUM else "Baja"

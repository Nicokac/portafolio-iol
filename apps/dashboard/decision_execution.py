from __future__ import annotations

from decimal import Decimal
from typing import Dict

from apps.core.services.fci_classification import is_liquidity_symbol

from apps.dashboard.decision_engine_utils import _coerce_optional_float


def _build_decision_parking_signal(parking_feature: Dict | None) -> Dict:
    parking_feature = parking_feature or {}
    summary = parking_feature.get("summary") or {}
    parking_count = int(summary.get("parking_count") or 0)
    parking_value_total = summary.get("parking_value_total") or Decimal("0")

    if not parking_feature.get("has_visible_parking") or parking_count <= 0:
        return {
            "has_signal": False,
            "severity": "info",
            "title": "",
            "summary": "",
            "parking_count": 0,
            "parking_value_total": Decimal("0"),
        }

    return {
        "has_signal": True,
        "severity": "warning",
        "title": "Parking visible antes de reforzar",
        "summary": f"Hay {parking_count} posición(es) con parking visible por {parking_value_total.quantize(Decimal('0.01'))}.",
        "parking_count": parking_count,
        "parking_value_total": parking_value_total,
    }


def _build_decision_market_history_signal(
    *,
    market_history_feature: Dict | None,
    recommendation: Dict | None,
    preferred_proposal: Dict | None,
) -> Dict:
    market_history_feature = market_history_feature or {}
    weak_blocks = {
        str(item.get("label") or "").strip()
        for item in market_history_feature.get("weak_blocks", [])
        if str(item.get("label") or "").strip()
    }
    overlap_blocks = []
    recommendation_block = str((recommendation or {}).get("block") or "").strip()
    if recommendation_block and recommendation_block in weak_blocks:
        overlap_blocks.append(recommendation_block)
    original_block_label = str((recommendation or {}).get("original_block_label") or "").strip()
    if (
        original_block_label
        and original_block_label in weak_blocks
        and original_block_label not in overlap_blocks
        and (
            (recommendation or {}).get("was_reprioritized_by_market_history")
            or (recommendation or {}).get("is_conditioned_by_market_history")
        )
    ):
        overlap_blocks.append(original_block_label)
    for block in (preferred_proposal or {}).get("purchase_plan_blocks") or []:
        block_label = str(block or "").strip()
        if block_label and block_label in weak_blocks and block_label not in overlap_blocks:
            overlap_blocks.append(block_label)

    if not overlap_blocks:
        return {
            "has_signal": False,
            "title": "",
            "summary": "",
            "overlap_blocks": [],
        }

    overlap_rows = [
        row for row in market_history_feature.get("rows", [])
        if str(row.get("bloque_estrategico") or "").strip() in set(overlap_blocks)
        and row.get("quality_status") == "weak"
    ]
    overlap_symbols = ", ".join(row["simbolo"] for row in overlap_rows[:3])
    summary = (
        f"El bloque sugerido viene con liquidez reciente débil en {', '.join(overlap_blocks)}."
    )
    if overlap_symbols:
        summary += f" Revisar spread y actividad reciente en {overlap_symbols} antes de comprar."

    return {
        "has_signal": True,
        "title": "Liquidez reciente débil en la zona sugerida",
        "summary": summary,
        "overlap_blocks": overlap_blocks,
    }


def _build_decision_operation_execution_signal(
    *,
    operation_execution_feature: Dict | None,
    preferred_proposal: Dict | None,
) -> Dict:
    operation_execution_feature = operation_execution_feature or {}
    preferred_proposal = preferred_proposal or {}
    tracked_symbols = list(operation_execution_feature.get("tracked_symbols") or [])
    matched_symbols_count = int(operation_execution_feature.get("matched_symbols_count") or 0)
    missing_symbols_count = int(operation_execution_feature.get("missing_symbols_count") or 0)
    execution_analytics = operation_execution_feature.get("execution_analytics") or {}
    fragmented_pct = Decimal(str(execution_analytics.get("fragmented_pct") or 0))
    observed_cost_status = str(execution_analytics.get("observed_cost_status") or "missing").strip()
    observed_cost_pct = Decimal(str(execution_analytics.get("fee_over_visible_amount_pct") or 0))
    coverage_pct = Decimal(str(operation_execution_feature.get("coverage_pct") or 0))

    if not preferred_proposal or not tracked_symbols:
        return {
            "has_signal": False,
            "severity": "info",
            "title": "",
            "summary": "",
            "status": "none",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    if matched_symbols_count == 0:
        return {
            "has_signal": True,
            "severity": "warning",
            "title": "Sin operaciones recientes comparables",
            "summary": "No hay compras ni ventas recientes de estos activos para estimar el costo.",
            "status": "missing",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    if missing_symbols_count > 0 or coverage_pct < Decimal("100"):
        return {
            "has_signal": True,
            "severity": "warning",
            "title": "Cobertura operativa parcial",
            "summary": f"Solo {matched_symbols_count} de {len(tracked_symbols)} símbolo(s) sugeridos tienen ejecución terminada reciente visible.",
            "status": "partial",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    if fragmented_pct >= Decimal("50"):
        return {
            "has_signal": True,
            "severity": "info",
            "title": "Ejecución reciente fragmentada",
            "summary": "La propuesta tiene referencia operativa reciente, pero con varias ejecuciones parciales en una parte relevante de las operaciones comparables.",
            "status": "fragmented",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    if observed_cost_status == "high":
        return {
            "has_signal": True,
            "severity": "warning",
            "title": "Costo observado alto",
            "summary": f"La huella operativa reciente muestra aranceles visibles cercanos a {observed_cost_pct}% del monto comparable.",
            "status": "costly",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    if observed_cost_status == "watch":
        return {
            "has_signal": True,
            "severity": "info",
            "title": "Costo observado a vigilar",
            "summary": f"La huella operativa reciente muestra aranceles visibles cercanos a {observed_cost_pct}% del monto comparable.",
            "status": "watch_cost",
            "tracked_symbols": tracked_symbols,
            "matched_symbols_count": matched_symbols_count,
            "missing_symbols_count": missing_symbols_count,
        }

    return {
        "has_signal": False,
        "severity": "success",
        "title": "",
        "summary": "",
        "status": "clean",
        "tracked_symbols": tracked_symbols,
        "matched_symbols_count": matched_symbols_count,
        "missing_symbols_count": missing_symbols_count,
    }


def _annotate_preferred_proposal_with_execution_quality(
    preferred_proposal: Dict | None,
    *,
    operation_execution_feature: Dict | None = None,
) -> Dict | None:
    if not preferred_proposal:
        return None

    enriched = dict(preferred_proposal)
    operation_execution_feature = operation_execution_feature or {}
    rows = list(operation_execution_feature.get("rows") or [])
    rows_by_symbol = {
        str(row.get("simbolo") or "").strip().upper(): row
        for row in rows
        if str(row.get("simbolo") or "").strip()
    }

    purchase_rows = []
    for purchase in list(enriched.get("purchase_plan") or []):
        symbol = str((purchase or {}).get("symbol") or "").strip().upper()
        if is_liquidity_symbol(symbol):
            continue
        operation_row = rows_by_symbol.get(symbol)
        if operation_row:
            coverage_status = "covered"
            coverage_label = "Con operaciones recientes"
            if operation_row.get("is_fragmented"):
                execution_label = "Fragmentada"
                execution_tone = "warning"
            elif str(operation_row.get("cost_status") or "") == "high":
                execution_label = "Costo alto"
                execution_tone = "warning"
            elif str(operation_row.get("cost_status") or "") == "watch":
                execution_label = "Costo a vigilar"
                execution_tone = "secondary"
            elif (operation_row.get("fees_ars") or 0) or (operation_row.get("fees_usd") or 0):
                execution_label = "Costo visible"
                execution_tone = "success"
            else:
                execution_label = "Parcial"
                execution_tone = "secondary"
        else:
            coverage_status = "missing"
            coverage_label = "Sin operaciones recientes"
            execution_label = "Sin referencia"
            execution_tone = "warning"

        purchase_rows.append(
            {
                "symbol": symbol,
                "amount": (purchase or {}).get("amount"),
                "has_execution_row": bool(operation_row),
                "coverage_status": coverage_status,
                "coverage_label": coverage_label,
                "execution_label": execution_label,
                "execution_tone": execution_tone,
                "fills_count": int((operation_row or {}).get("fills_count") or 0),
                "fee_over_amount_pct": (operation_row or {}).get("fee_over_amount_pct"),
                "cost_status": (operation_row or {}).get("cost_status") or "",
                "executed_amount": (operation_row or {}).get("executed_amount"),
                "fecha_label": (operation_row or {}).get("fecha_label") or "",
            }
        )

    best_row = next(
        (
            row for row in purchase_rows
            if row["coverage_status"] == "covered" and row["execution_tone"] == "success"
        ),
        None,
    )
    if best_row is None:
        best_row = next((row for row in purchase_rows if row["coverage_status"] == "covered"), None)
    weakest_row = next((row for row in purchase_rows if row["coverage_status"] == "missing"), None)
    if weakest_row is None:
        weakest_row = next((row for row in purchase_rows if row["execution_tone"] == "warning"), None)

    if best_row and weakest_row and best_row["symbol"] != weakest_row["symbol"]:
        execution_summary = (
            f"{best_row['symbol']} hoy tiene la mejor huella operativa visible; "
            f"{weakest_row['symbol']} pide más validación antes de ejecutarlo."
        )
        execution_order_label = "Ejecutar primero"
        execution_order_summary = (
            f"Arrancar por {best_row['symbol']} y dejar {weakest_row['symbol']} para una validación adicional."
        )
    elif best_row:
        execution_summary = f"{best_row['symbol']} es el tramo con mejor referencia operativa visible dentro de la propuesta."
        execution_order_label = "Ejecutar primero"
        execution_order_summary = f"Si avanzás con esta propuesta, conviene empezar por {best_row['symbol']}."
    elif weakest_row:
        execution_summary = f"{weakest_row['symbol']} no tiene operaciones recientes comparables."
        execution_order_label = "Validar primero"
        execution_order_summary = f"Antes de comprar, revisá precio y costos de {weakest_row['symbol']}."
    else:
        execution_summary = ""
        execution_order_label = ""
        execution_order_summary = ""

    enriched["execution_quality"] = {
        "has_rows": bool(purchase_rows),
        "rows": purchase_rows,
        "best_symbol": (best_row or {}).get("symbol") or "",
        "weakest_symbol": (weakest_row or {}).get("symbol") or "",
        "summary": execution_summary,
        "execution_order_label": execution_order_label,
        "execution_order_summary": execution_order_summary,
    }
    return enriched


def _build_decision_action_suggestions(
    strategy_bias: str | None,
    *,
    parking_signal: Dict | None = None,
    market_history_signal: Dict | None = None,
    operation_execution_signal: Dict | None = None,
) -> list[Dict]:
    suggestions = []
    if strategy_bias == "deploy_cash":
        suggestions.append(
            {
                "type": "allocation",
                "message": "Tenés capital disponible para invertir",
                "suggestion": "Evaluar asignar entre 20% y 40% del cash.",
            }
        )
    elif strategy_bias == "rebalance":
        suggestions.append(
            {
                "type": "rebalance",
                "message": "Cartera altamente invertida",
                "suggestion": "Evaluar reducir la concentración en las posiciones más grandes.",
            }
        )
    if (parking_signal or {}).get("has_signal"):
        suggestions.append(
            {
                "type": "parking",
                "message": "Hay posiciones con parking visible en cartera",
                "suggestion": "Conviene revisar esas restricciones antes de reforzar la misma zona de exposición.",
            }
        )
    if (market_history_signal or {}).get("has_signal"):
        suggestions.append(
            {
                "type": "market_history",
                "message": "La liquidez reciente del bloque sugerido viene débil",
                "suggestion": "Conviene priorizar compras en zonas con mejor spread y actividad reciente o esperar un punto de entrada más limpio.",
            }
        )
    if (operation_execution_signal or {}).get("status") in {"missing", "partial"}:
        suggestions.append(
            {
                "type": "operation_execution",
                "message": "Tenés pocas operaciones recientes de estos activos",
                "suggestion": "Conviene revisar precio y costos antes de comprar.",
            }
        )
    elif (operation_execution_signal or {}).get("status") in {"costly", "watch_cost"}:
        suggestions.append(
            {
                "type": "operation_cost",
                "message": "La huella reciente muestra fricción operativa visible",
                "suggestion": "Conviene revisar aranceles observados y tamaño de orden antes de priorizar esta compra.",
            }
        )
    return suggestions


def _build_decision_execution_gate(
    *,
    parking_signal: Dict | None,
    operation_execution_signal: Dict | None = None,
    preferred_proposal: Dict | None,
) -> Dict:
    if (parking_signal or {}).get("has_signal") or (preferred_proposal or {}).get("is_conditioned_by_parking"):
        return {
            "has_blocker": True,
            "key": "review_parking",
            "status": "review_parking",
            "title": "Revisar restricciones antes de ejecutar",
            "summary": "La propuesta puede seguir siendo válida, pero conviene revisar primero el parking visible antes de desplegar más capital.",
            "primary_cta_label": "Revisar antes de ejecutar",
            "primary_cta_tone": "warning",
        }
    if (operation_execution_signal or {}).get("status") in {"missing", "partial"}:
        return {
            "has_blocker": True,
            "key": "review_execution",
            "status": "review_execution",
            "title": "Revisar precio y costos antes de comprar",
            "summary": (operation_execution_signal or {}).get("summary") or "No hay operaciones recientes de estos activos para estimar el costo.",
            "primary_cta_label": "Revisar antes de comprar",
            "primary_cta_tone": "warning",
        }
    if preferred_proposal:
        return {
            "has_blocker": False,
            "key": "ready",
            "status": "ready",
            "title": "",
            "summary": "",
            "primary_cta_label": "Ejecutar decisión",
            "primary_cta_tone": "success",
        }
    return {
        "has_blocker": False,
        "status": "pending",
        "title": "",
        "summary": "",
        "primary_cta_label": "Ejecutar decisión",
        "primary_cta_tone": "success",
    }


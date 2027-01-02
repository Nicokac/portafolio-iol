import hashlib
import json
from typing import Dict

from apps.dashboard.monthly_contribution import MIN_MONTHLY_CONTRIBUTION
from apps.core.services.candidate_asset_ranking_service import CandidateAssetRankingService
from apps.core.services.fci_classification import is_liquidity_symbol
from apps.core.services.incremental_portfolio_simulator import (
    IncrementalPortfolioSimulator,
    score_incremental_simulation,
)
from apps.core.services.monthly_allocation_service import MonthlyAllocationService
from apps.dashboard.decision_engine import (
    _build_manual_incremental_execution_readiness,
    _build_manual_incremental_execution_readiness_summary,
)
from apps.dashboard.decision_execution import (
    _annotate_preferred_proposal_with_execution_quality,
    _build_decision_operation_execution_signal,
)
from apps.dashboard.incremental_comparators import (
    _build_comparable_candidate_blocks,
    _build_incremental_comparator_summary,
    _build_incremental_readiness_filter_metadata,
    _build_incremental_readiness_filter_options,
    _build_manual_incremental_comparison_form_state,
    _build_preferred_incremental_explanation,
    _build_preferred_proposal_context,
    _build_runner_up_purchase_plan,
    _build_split_largest_block_purchase_plan,
    _build_top_candidate_purchase_plan,
    _extract_best_incremental_proposal,
    _format_incremental_readiness_filter_label,
    _normalize_incremental_proposal_item,
    _normalize_incremental_readiness_filter,
    _preferred_source_priority_rank,
    _query_param_value,
    _score_incremental_simulation,
)
from apps.dashboard.incremental_simulation_comparison import (
    build_empty_incremental_comparison_payload,
    build_empty_operational_tiebreak,
    build_incremental_comparison_payload,
    build_simulated_incremental_proposal,
)
from apps.dashboard.operation_execution import (
    build_operation_execution_feature_context as _build_operation_execution_feature_context,
)
from apps.dashboard.purchase_units import (
    annotate_unit_prices,
    build_unit_prices,
    build_whole_unit_plan,
    plan_total,
)
from apps.dashboard.selector_cache import _get_cached_selector_result, _safe_percentage


def get_monthly_allocation_plan(capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION) -> Dict:
    """Reparte el aporte segun los objetivos y elige los bloques dentro de cada grupo."""
    # Lazy: selectors.py importa este modulo.
    from apps.dashboard.selectors import get_objetivos_patrimonio

    cache_key = f"monthly_allocation_plan:{int(capital_amount)}"

    def build():
        service = MonthlyAllocationService(objetivos_loader=get_objetivos_patrimonio)
        return service.build_plan(capital_amount)

    return _get_cached_selector_result(cache_key, build)


def get_candidate_asset_ranking(capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION) -> Dict:
    """Devuelve el ranking de activos candidatos dentro de los bloques recomendados."""
    # Lazy: selectors.py importa este modulo.
    from apps.dashboard.selectors import get_latest_portafolio_data

    cache_key = f"candidate_asset_ranking:{int(capital_amount)}"

    def build():
        simulator = IncrementalPortfolioSimulator()

        def score_impact(symbol: str, amount: float) -> float:
            plan = [{"symbol": symbol, "amount": amount}]
            return score_incremental_simulation(simulator.simulate({"capital_amount": amount, "purchase_plan": plan}))

        service = CandidateAssetRankingService(
            monthly_allocation_loader=get_monthly_allocation_plan,
            impact_scorer=score_impact,
        )
        ranking = service.build_ranking(capital_amount)
        return annotate_unit_prices(ranking, build_unit_prices(get_latest_portafolio_data()))

    return _get_cached_selector_result(cache_key, build)


def get_operation_execution_feature_context(
    *,
    purchase_plan: list[dict] | None = None,
    lookback_days: int = 180,
    symbol_limit: int = 3,
) -> Dict:
    # Dejar plata en caucion no es una compra: no hay precio ni costo que revisar.
    plan = [item for item in purchase_plan or [] if not is_liquidity_symbol((item or {}).get("symbol"))]
    tracked_symbols = []
    for item in plan:
        symbol = str((item or {}).get("symbol") or "").strip().upper()
        if symbol and symbol not in tracked_symbols:
            tracked_symbols.append(symbol)
    cache_key = "operation_execution_feature:no_symbols"
    if tracked_symbols:
        cache_key = f"operation_execution_feature:{','.join(tracked_symbols)}:{int(lookback_days)}:{int(symbol_limit)}"

    def build():
        return _build_operation_execution_feature_context(
            purchase_plan=plan,
            lookback_days=lookback_days,
            symbol_limit=symbol_limit,
            safe_percentage=_safe_percentage,
        )

    return _get_cached_selector_result(cache_key, build)


def get_incremental_portfolio_simulation(capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION) -> Dict:
    """Construye una simulacion incremental default usando top candidato por bloque recomendado."""
    cache_key = f"incremental_portfolio_simulation:{int(capital_amount)}"

    def build():
        monthly_plan = get_monthly_allocation_plan(capital_amount=capital_amount)
        candidate_ranking = get_candidate_asset_ranking(capital_amount=capital_amount)
        simulator = IncrementalPortfolioSimulator()
        proposal = _build_top_candidate_purchase_plan(monthly_plan, candidate_ranking)
        if not proposal["purchase_plan"]:
            return {
                "capital_amount": float(capital_amount),
                "purchase_plan": [],
                "selected_candidates": [],
                "unmapped_blocks": proposal["unmapped_blocks"],
                "before": {},
                "after": {},
                "delta": {},
                "interpretation": "Todavía no hay candidatos suficientes para construir una simulación incremental base.",
                "warnings": [],
                "selection_basis": "top_candidate_per_recommended_block",
            }

        simulator = IncrementalPortfolioSimulator()
        simulation = simulator.simulate(
            {
                "capital_amount": plan_total(proposal["purchase_plan"]),
                "purchase_plan": proposal["purchase_plan"],
            }
        )
        return {
            "capital_amount": float(capital_amount),
            "purchase_plan": proposal["purchase_plan"],
            "selected_candidates": proposal["selected_candidates"],
            "unmapped_blocks": proposal["unmapped_blocks"],
            "before": simulation["before"],
            "after": simulation["after"],
            "delta": simulation["delta"],
            "interpretation": simulation["interpretation"],
            "warnings": simulation.get("warnings", []),
            "selection_basis": "top_candidate_per_recommended_block",
        }

    return _get_cached_selector_result(cache_key, build)


def get_incremental_portfolio_simulation_comparison(
    query_params=None,
    *,
    capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION,
) -> Dict:
    """Compara variantes simples de propuestas incrementales sobre el mismo capital mensual."""
    cache_key = f"incremental_portfolio_simulation_comparison:{int(capital_amount)}"
    readiness_filter = _normalize_incremental_readiness_filter(
        _query_param_value(query_params, "comparison_readiness_filter")
    )

    def build():
        monthly_plan = get_monthly_allocation_plan(capital_amount=capital_amount)
        candidate_ranking = get_candidate_asset_ranking(capital_amount=capital_amount)
        simulator = IncrementalPortfolioSimulator()

        proposals = []
        for proposal_key, label, builder in (
            ("top_candidate_per_block", "Mejor candidato de cada bloque", _build_top_candidate_purchase_plan),
            ("runner_up_when_available", "Segundo candidato de cada bloque", _build_runner_up_purchase_plan),
            ("split_largest_block_top_two", "Repartir el bloque más grande", _build_split_largest_block_purchase_plan),
        ):
            proposal = builder(monthly_plan, candidate_ranking)
            if not proposal["purchase_plan"]:
                proposals.append(
                    _normalize_incremental_proposal_item(
                        {
                            "proposal_key": proposal_key,
                            "label": label,
                            "purchase_plan": [],
                            "selected_candidates": [],
                            "unmapped_blocks": proposal["unmapped_blocks"],
                            "simulation": {
                                "before": {},
                                "after": {},
                                "delta": {
                                    "expected_return_change": None,
                                    "real_expected_return_change": None,
                                    "fragility_change": None,
                                    "scenario_loss_change": None,
                                    "risk_concentration_change": None,
                                },
                                "interpretation": "No hay candidatos suficientes para construir esta variante.",
                            },
                            "comparison_score": None,
                        }
                    )
                )
                continue

            enriched = build_simulated_incremental_proposal(
                base_payload={
                    "proposal_key": proposal_key,
                    "label": label,
                    "selected_candidates": proposal["selected_candidates"],
                    "unmapped_blocks": proposal["unmapped_blocks"],
                },
                capital_amount=plan_total(proposal["purchase_plan"]),
                purchase_plan=proposal["purchase_plan"],
                operation_execution_feature_getter=get_operation_execution_feature_context,
                simulator=simulator,
            )
            proposals.append(enriched)
        payload = build_incremental_comparison_payload(
            proposals=sorted(
                proposals,
                key=lambda item: float("-inf")
                if item["comparison_score"] is None
                else float(item["comparison_score"]),
                reverse=True,
            ),
            readiness_filter=readiness_filter,
            lead_label="Mejor balance actual",
            use_operational_tiebreak=False,
        )
        payload["capital_amount"] = float(capital_amount)
        payload["operational_tiebreak"] = build_empty_operational_tiebreak()
        payload["display_summary"] = _build_incremental_comparator_summary(
            lead_label="Mejor balance actual",
            best_label=payload["best_label"],
            best_execution_readiness=payload["best_execution_readiness"],
            operational_tiebreak=payload["operational_tiebreak"],
        )
        return payload

    return _get_cached_selector_result(cache_key, build)


def get_manual_incremental_portfolio_simulation_comparison(
    query_params,
    *,
    default_capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION,
) -> Dict:
    """Compara planes incrementales definidos manualmente desde Planeacion."""
    form_state = _build_manual_incremental_comparison_form_state(
        query_params,
        default_capital_amount=default_capital_amount,
    )
    readiness_filter = _normalize_incremental_readiness_filter(
        _query_param_value(query_params, "manual_compare_readiness_filter")
    )
    normalized_plans = form_state["normalized_plans"]
    if not normalized_plans:
        return build_empty_incremental_comparison_payload(
            submitted=form_state["submitted"],
            readiness_filter=readiness_filter,
            lead_label="Mejor balance manual",
            form_state=form_state,
        )

    signature = hashlib.md5(
        json.dumps(
            [
                {
                    "proposal_key": plan["proposal_key"],
                    "capital_amount": plan["capital_amount"],
                    "purchase_plan": plan["purchase_plan"],
                }
                for plan in normalized_plans
            ],
            sort_keys=True,
        ).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    cache_key = f"manual_incremental_portfolio_simulation_comparison:{signature}"

    def build():
        simulator = IncrementalPortfolioSimulator()
        proposals = []
        for plan in normalized_plans:
            proposal = build_simulated_incremental_proposal(
                base_payload={
                    "proposal_key": plan["proposal_key"],
                    "label": plan["label"],
                    "capital_amount": plan["capital_amount"],
                    "input_warnings": plan["warnings"],
                    "execution_order_label": plan.get("execution_order_label") or "",
                    "execution_order_summary": plan.get("execution_order_summary") or "",
                },
                capital_amount=plan["capital_amount"],
                purchase_plan=plan["purchase_plan"],
                operation_execution_feature_getter=get_operation_execution_feature_context,
                simulator=simulator,
            )
            proposals.append(proposal)
        payload = build_incremental_comparison_payload(
            proposals=proposals,
            readiness_filter=readiness_filter,
            lead_label="Mejor balance manual",
            submitted=form_state["submitted"],
            form_state=form_state,
            use_operational_tiebreak=True,
        )
        return payload

    return _get_cached_selector_result(cache_key, build)


def get_candidate_incremental_portfolio_comparison(
    query_params,
    *,
    capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION,
) -> Dict:
    """Compara candidatos individuales dentro de un bloque recomendado."""
    monthly_plan = get_monthly_allocation_plan(capital_amount=capital_amount)
    candidate_ranking = get_candidate_asset_ranking(capital_amount=capital_amount)
    comparable_blocks = _build_comparable_candidate_blocks(monthly_plan, candidate_ranking)
    requested_block = str(_query_param_value(query_params, "candidate_compare_block", "")).strip()
    submitted = str(_query_param_value(query_params, "candidate_compare", "")).strip() == "1"
    readiness_filter = _normalize_incremental_readiness_filter(
        _query_param_value(query_params, "candidate_compare_readiness_filter")
    )

    selected_block = requested_block if requested_block in {item["bucket"] for item in comparable_blocks} else None
    if selected_block is None and comparable_blocks:
        selected_block = comparable_blocks[0]["bucket"]

    if selected_block is None:
        return build_empty_incremental_comparison_payload(
            submitted=submitted,
            readiness_filter=readiness_filter,
            lead_label="Mejor candidato actual",
            available_blocks=comparable_blocks,
            selected_block=None,
            selected_label=None,
            block_amount=None,
        )

    selected_block_data = next(item for item in comparable_blocks if item["bucket"] == selected_block)
    signature = hashlib.md5(
        json.dumps(
            {
                "selected_block": selected_block,
                "block_amount": selected_block_data["suggested_amount"],
                "candidates": selected_block_data["candidates"],
            },
            sort_keys=True,
        ).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    cache_key = f"candidate_incremental_portfolio_comparison:{signature}"

    def build():
        simulator = IncrementalPortfolioSimulator()
        proposals = []
        for candidate in selected_block_data["candidates"][:3]:
            purchase_plan = build_whole_unit_plan(
                [
                    {
                        "symbol": candidate["asset"],
                        "amount": float(selected_block_data["suggested_amount"]),
                        "unit_price": candidate.get("unit_price"),
                    }
                ]
            )
            if not purchase_plan:
                continue
            proposal = build_simulated_incremental_proposal(
                base_payload={
                    "proposal_key": candidate["asset"],
                    "label": candidate["asset"],
                    "candidate": candidate,
                },
                capital_amount=plan_total(purchase_plan),
                purchase_plan=purchase_plan,
                operation_execution_feature_getter=get_operation_execution_feature_context,
                simulator=simulator,
            )
            proposals.append(proposal)
        return build_incremental_comparison_payload(
            proposals=proposals,
            readiness_filter=readiness_filter,
            lead_label="Mejor candidato actual",
            selected_label=selected_block_data["label"],
            submitted=submitted,
            available_blocks=comparable_blocks,
            selected_block=selected_block,
            block_amount=selected_block_data["suggested_amount"],
            use_operational_tiebreak=True,
        )

    return _get_cached_selector_result(cache_key, build)


def get_candidate_split_incremental_portfolio_comparison(
    query_params,
    *,
    capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION,
) -> Dict:
    """Compara concentrar el bloque en un candidato vs repartirlo entre top 2."""
    monthly_plan = get_monthly_allocation_plan(capital_amount=capital_amount)
    candidate_ranking = get_candidate_asset_ranking(capital_amount=capital_amount)
    comparable_blocks = _build_comparable_candidate_blocks(monthly_plan, candidate_ranking)
    split_blocks = [block for block in comparable_blocks if len(block["candidates"]) >= 2]
    requested_block = str(_query_param_value(query_params, "candidate_split_block", "")).strip()
    submitted = str(_query_param_value(query_params, "candidate_split_compare", "")).strip() == "1"
    readiness_filter = _normalize_incremental_readiness_filter(
        _query_param_value(query_params, "candidate_split_readiness_filter")
    )

    selected_block = requested_block if requested_block in {item["bucket"] for item in split_blocks} else None
    if selected_block is None and split_blocks:
        selected_block = split_blocks[0]["bucket"]

    if selected_block is None:
        return build_empty_incremental_comparison_payload(
            submitted=submitted,
            readiness_filter=readiness_filter,
            lead_label="Mejor construcción actual",
            available_blocks=split_blocks,
            selected_block=None,
            selected_label=None,
            block_amount=None,
        )

    selected_block_data = next(item for item in split_blocks if item["bucket"] == selected_block)
    signature = hashlib.md5(
        json.dumps(
            {
                "selected_block": selected_block,
                "block_amount": selected_block_data["suggested_amount"],
                "candidates": selected_block_data["candidates"][:2],
            },
            sort_keys=True,
        ).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    cache_key = f"candidate_split_incremental_portfolio_comparison:{signature}"

    def build():
        simulator = IncrementalPortfolioSimulator()
        top_candidate = selected_block_data["candidates"][0]
        runner_up = selected_block_data["candidates"][1]
        total_amount = round(float(selected_block_data["suggested_amount"]), 2)
        half_amount = round(total_amount / 2.0, 2)
        remainder_amount = round(total_amount - half_amount, 2)

        variants = [
            {
                "proposal_key": "single_top_candidate",
                "label": f"Concentrado en {top_candidate['asset']}",
                "purchase_plan": [{"symbol": top_candidate["asset"], "amount": total_amount}],
                "composition": [top_candidate["asset"]],
            },
            {
                "proposal_key": "split_top_two",
                "label": f"Repartir {top_candidate['asset']} + {runner_up['asset']}",
                "purchase_plan": [
                    {"symbol": top_candidate["asset"], "amount": half_amount},
                    {"symbol": runner_up["asset"], "amount": remainder_amount},
                ],
                "composition": [top_candidate["asset"], runner_up["asset"]],
            },
        ]

        proposals = []
        unit_prices = {item["asset"]: item.get("unit_price") for item in (top_candidate, runner_up)}
        for variant in variants:
            variant_plan = build_whole_unit_plan(
                [{**item, "unit_price": unit_prices[item["symbol"]]} for item in variant["purchase_plan"]]
            )
            if len(variant_plan) < len(variant["purchase_plan"]):
                continue
            proposal = build_simulated_incremental_proposal(
                base_payload={
                    "proposal_key": variant["proposal_key"],
                    "label": variant["label"],
                    "composition": variant["composition"],
                },
                capital_amount=plan_total(variant_plan),
                purchase_plan=variant_plan,
                operation_execution_feature_getter=get_operation_execution_feature_context,
                simulator=simulator,
            )
            proposals.append(proposal)
        return build_incremental_comparison_payload(
            proposals=proposals,
            readiness_filter=readiness_filter,
            lead_label="Mejor construcción actual",
            selected_label=selected_block_data["label"],
            submitted=submitted,
            available_blocks=split_blocks,
            selected_block=selected_block,
            block_amount=total_amount,
            use_operational_tiebreak=True,
        )

    return _get_cached_selector_result(cache_key, build)


def get_preferred_incremental_portfolio_proposal(
    query_params,
    *,
    capital_amount: int | float = MIN_MONTHLY_CONTRIBUTION,
) -> Dict:
    """Sintetiza la mejor propuesta incremental disponible entre los comparadores activos."""
    auto = get_incremental_portfolio_simulation_comparison(capital_amount=capital_amount)
    candidate = get_candidate_incremental_portfolio_comparison(query_params, capital_amount=capital_amount)
    split = get_candidate_split_incremental_portfolio_comparison(query_params, capital_amount=capital_amount)
    manual = get_manual_incremental_portfolio_simulation_comparison(
        query_params,
        default_capital_amount=capital_amount,
    )

    candidates = []
    for source_key, label, payload in (
        ("automatic_variants", "Comparador automático", auto),
        ("candidate_block", "Comparador por candidato", candidate),
        ("candidate_split", "Comparador por reparto", split),
        ("manual_plan", "Comparador manual", manual),
    ):
        best_item = _extract_best_incremental_proposal(payload)
        if best_item is None:
            continue
        # Estos comparadores evaluan un solo bloque: compiten solo si ese bloque es todo el aporte.
        block_amount = payload.get("block_amount")
        is_partial = block_amount is not None and float(block_amount) < float(capital_amount)
        candidates.append(
            _normalize_incremental_proposal_item(
                {
                    "is_partial": is_partial,
                    "source_key": source_key,
                    "source_label": label,
                    "proposal_key": best_item["proposal_key"],
                    "proposal_label": best_item.get("proposal_label") or best_item.get("label"),
                    "purchase_plan": best_item.get("purchase_plan", []),
                    "comparison_score": best_item.get("comparison_score"),
                    "simulation": best_item.get("simulation", {}),
                    "selected_context": _build_preferred_proposal_context(source_key, payload),
                    "priority_rank": _preferred_source_priority_rank(source_key, payload),
                }
            )
        )

    full_candidates = [
        item for item in candidates if not item["is_partial"] and item["comparison_score"] is not None
    ]
    if full_candidates:
        candidates = full_candidates

    best = None
    if candidates:
        best = sorted(
            candidates,
            key=lambda item: (
                float(item["comparison_score"] if item["comparison_score"] is not None else float("-inf")),
                item["priority_rank"],
            ),
            reverse=True,
        )[0]

    return {
        "candidates": candidates,
        "preferred": best,
        "has_manual_override": bool(manual.get("submitted") and manual.get("proposals")),
        "explanation": _build_preferred_incremental_explanation(best, manual),
    }

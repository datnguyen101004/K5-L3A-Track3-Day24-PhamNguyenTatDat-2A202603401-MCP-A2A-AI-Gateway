"""Multi-agent customer complaint investigation workflow for Day 24 L3A."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

_PAYMENT_KEYWORDS = (
    "charged twice",
    "double charge",
    "same charge twice",
    "more than one charge",
    "charged more",
    "does not match",
    "wrong with the payment",
)
_DELIVERY_KEYWORDS = (
    "late",
    "promised date",
    "never received",
    "compensation",
    "refund of the shipping",
)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip().replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _classify_intent(message: str) -> str:
    lower = message.lower()
    if any(kw in lower for kw in _PAYMENT_KEYWORDS):
        return "payment"
    if any(kw in lower for kw in _DELIVERY_KEYWORDS):
        return "delivery"
    if "canceled" in lower or "refund" in lower:
        return "refund_or_cancel"
    if "unavailable" in lower or "out of stock" in lower:
        return "unavailable"
    return "general"


class _TraceHelper:
    """Scoped helper that records observable multi-agent trace events and owned refs."""

    def __init__(self, case_id: str, trace: TraceWriter) -> None:
        self.case_id = case_id
        self.trace = trace
        self.consumed_refs: set[str] = set()

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consume(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> str:
        ref = str(evidence["evidence_ref"])
        self.consumed_refs.add(ref)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return ref

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, refs: list[str]) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=list(dict.fromkeys(refs))[:20],
        )

    def verify(self, decision_code: str, refs: list[str]) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=decision_code,
            evidence_refs=list(dict.fromkeys(refs))[:20],
        )


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


async def _run_order_agent(
    case_id: str, order_id: str, gateway: ResilientGateway, helper: _TraceHelper
) -> tuple[dict[str, Any], str]:
    helper.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=case_id, order_id=order_id)
    order_ref = helper.consume("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]
    if not order_data.get("found", True):
        helper.handoff("order-agent", "ORDER_NOT_FOUND")
        return order_data, order_ref
    status = str(order_data.get("order_status", "")).upper() or "UNKNOWN"
    helper.handoff("order-agent", f"ORDER_{status}")
    return order_data, order_ref


async def _fetch_order_items(
    case_id: str, order_id: str, gateway: ResilientGateway, helper: _TraceHelper, reason: str
) -> tuple[list[dict[str, Any]], str]:
    helper.assign("order-agent", reason)
    items_ev = await gateway.call("get_order_items", case_id=case_id, order_id=order_id)
    items_ref = helper.consume("order-agent", "get_order_items", items_ev)
    items = list(items_ev["data"].get("items") or [])
    helper.handoff("order-agent", "ITEMS_LOADED" if items else "ITEMS_EMPTY")
    return items, items_ref


async def _run_payment_agent(
    case_id: str, order_id: str, gateway: ResilientGateway, helper: _TraceHelper
) -> tuple[list[dict[str, Any]], str]:
    helper.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=case_id, order_id=order_id)
    pay_ref = helper.consume("payment-agent", "get_payments", pay_ev)
    payments = list(pay_ev["data"].get("payments") or [])
    helper.handoff("payment-agent", "PAYMENTS_LOADED" if payments else "NO_PAYMENTS")
    return payments, pay_ref


async def _run_shipment_agent(
    case_id: str, order_id: str, gateway: ResilientGateway, helper: _TraceHelper
) -> tuple[dict[str, Any], str]:
    helper.assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await gateway.call("get_shipment", case_id=case_id, order_id=order_id)
    ship_ref = helper.consume("shipment-agent", "get_shipment", ship_ev)
    ship_data = ship_ev["data"]
    helper.handoff(
        "shipment-agent",
        "SHIPMENT_FOUND" if ship_data.get("found", True) else "SHIPMENT_NOT_FOUND",
    )
    return ship_data, ship_ref


async def _run_refund_agent(
    case_id: str, order_id: str, gateway: ResilientGateway, helper: _TraceHelper
) -> tuple[list[dict[str, Any]], str]:
    helper.assign("refund-agent", "CHECK_REFUNDS")
    ref_ev = await gateway.call("get_refunds", case_id=case_id, order_id=order_id)
    ref_id = helper.consume("refund-agent", "get_refunds", ref_ev)
    refunds = list(ref_ev["data"].get("refunds") or [])
    helper.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUNDS")
    return refunds, ref_id


async def _run_policy_agent(
    case_id: str, topic: str, gateway: ResilientGateway, helper: _TraceHelper, decision_code: str
) -> tuple[dict[str, Any], str]:
    helper.assign("policy-agent", f"FETCH_POLICY_{topic.upper()}")
    pol_ev = await gateway.call("get_policy", case_id=case_id, topic=topic)
    pol_ref = helper.consume("policy-agent", "get_policy", pol_ev)
    helper.policy_decided(decision_code, [pol_ref])
    helper.handoff("policy-agent", f"POLICY_{topic.upper()}_APPLIED")
    return pol_ev["data"], pol_ref


def _find_duplicate_captures(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, float]] = set()
    duplicates: list[dict[str, Any]] = []
    for p in payments:
        if p.get("status") != "captured":
            continue
        auth_id = str(p.get("authorization_id") or "")
        val = round(float(p.get("payment_value") or 0.0), 2)
        key = (auth_id, val)
        if auth_id and key in seen:
            duplicates.append(p)
        else:
            seen.add(key)
    return duplicates


def _verify_and_finalize(
    draft: dict[str, Any],
    *,
    case_id: str,
    consumed_refs: set[str],
    valid_entities: dict[str, set[str]],
    helper: _TraceHelper,
) -> dict[str, Any]:
    """Verifier agent: checks invariants and downgrades rather than inventing data."""
    reasons: list[str] = []

    assessment = draft["assessment"]
    issue = assessment["primary_issue"]
    status = assessment["case_status"]
    confidence = float(assessment["confidence"])
    fin = draft["financial_resolution"]
    total_refund = round(float(fin["recommended_refund_brl"]), 2)
    lines_sum = round(sum(float(line["amount_brl"]) for line in fin["refund_lines"]), 2)

    if lines_sum != total_refund:
        reasons.append("REFUND_SUM_MISMATCH")
    if status == "no_action" and (total_refund > 0 or fin["refund_lines"]):
        reasons.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not draft["resolution_actions"]:
        reasons.append("ACTION_REQUIRED_WITHOUT_ACTIONS")
    if not (0.0 <= confidence <= 1.0):
        reasons.append("CONFIDENCE_OUT_OF_BOUNDS")

    refs = _unique(draft["evidence_refs"])
    if not refs or any(r not in consumed_refs for r in refs):
        reasons.append("UNCONSUMED_EVIDENCE_REF")
    draft["evidence_refs"] = refs[:30]

    entities = draft["affected_entities"]
    for field in ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids"):
        entities[field] = _unique(entities[field])[:20]
        if any(val not in valid_entities[field] for val in entities[field]):
            reasons.append(f"INVALID_ENTITY_{field.upper()}")

    if issue == "insufficient_evidence" and (total_refund > 0 or confidence > 0.4):
        reasons.append("INSUFFICIENT_EVIDENCE_INVARIANT")

    if reasons:
        downgraded_refs = [r for r in refs if r in consumed_refs][:30]
        draft["assessment"] = {
            "primary_issue": "insufficient_evidence",
            "case_status": "needs_investigation",
            "confidence": 0.2,
        }
        draft["root_cause_analysis"] = {
            "ranked_causes": [{"cause_code": reasons[0], "rank": 1}],
            "responsible_parties": [{"party_type": "unknown", "party_id": None}],
        }
        draft["financial_resolution"] = {
            "currency": "BRL",
            "recommended_refund_brl": 0.0,
            "refund_lines": [],
        }
        draft["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
        draft["evidence_refs"] = downgraded_refs
        helper.verify(f"DOWNGRADED_{reasons[0]}", downgraded_refs)
        return draft

    helper.verify("PASS", refs)
    return draft


def _build_insufficient_output(
    case_id: str, cause_code: str, refs: list[str]
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": "insufficient_evidence",
            "case_status": "needs_investigation",
            "confidence": 0.2,
        },
        "affected_entities": {
            "order_ids": [],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": [],
            "shipment_ids": [],
        },
        "claim_assessments": [
            {
                "claim_id": "primary_claim",
                "verdict": "insufficient_evidence",
                "confidence": 0.2,
                "evidence_refs": list(dict.fromkeys(refs))[:30],
            }
        ],
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": [{"party_type": "unknown", "party_id": None}],
        },
        "evidence_refs": list(dict.fromkeys(refs))[:30],
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 0.0,
            "refund_lines": [],
        },
        "resolution_actions": ["ESCALATE_TO_MANUAL_REVIEW"],
    }


async def _solve_non_delivered(
    case: dict[str, Any],
    order_id: str,
    order_data: dict[str, Any],
    order_ref: str,
    gateway: ResilientGateway,
    helper: _TraceHelper,
    valid_entities: dict[str, set[str]],
) -> dict[str, Any]:
    cid = case["case_id"]
    status = order_data.get("order_status")
    received_dt = _parse_ts(case.get("received_at"))

    if status == "canceled":
        refunds, refund_ref = await _run_refund_agent(cid, order_id, gateway, helper)
        if refunds:
            for r in refunds:
                if r.get("payment_reference"):
                    valid_entities["payment_references"].add(r["payment_reference"])
            failed = [r for r in refunds if r.get("status") == "failed"]
            pending = [r for r in refunds if r.get("status") == "pending"]
            pol_data, pol_ref = await _run_policy_agent(
                cid, "refund_sla", gateway, helper, "CHECK_REFUND_SLA"
            )
            refs = [order_ref, refund_ref, pol_ref]
            pay_refs = _unique(
                [str(r["payment_reference"]) for r in refunds if r.get("payment_reference")]
            )

            if failed:
                refund_lines = [
                    {
                        "reason_code": "REISSUE_FAILED_REFUND",
                        "amount_brl": round(float(r["amount"]), 2),
                        "entity_id": str(r["refund_id"]),
                    }
                    for r in failed
                ]
                total = round(sum(line["amount_brl"] for line in refund_lines), 2)
                return {
                    "schema_version": OUTPUT_SCHEMA_VERSION,
                    "case_id": cid,
                    "assessment": {
                        "primary_issue": "refund_failed",
                        "case_status": "action_required",
                        "confidence": 0.95,
                    },
                    "affected_entities": {
                        "order_ids": [order_id],
                        "item_ids": [],
                        "seller_ids": [],
                        "payment_references": pay_refs,
                        "shipment_ids": [],
                    },
                    "claim_assessments": [
                        {
                            "claim_id": "primary_claim",
                            "verdict": "supported",
                            "confidence": 0.95,
                            "evidence_refs": refs,
                        }
                    ],
                    "root_cause_analysis": {
                        "ranked_causes": [
                            {"cause_code": "REFUND_FAILED_PAYMENT_PROVIDER", "rank": 1}
                        ],
                        "responsible_parties": [
                            {"party_type": "payment_provider", "party_id": None}
                        ],
                    },
                    "evidence_refs": refs,
                    "data_conflicts": [],
                    "financial_resolution": {
                        "currency": "BRL",
                        "recommended_refund_brl": total,
                        "refund_lines": refund_lines,
                    },
                    "resolution_actions": ["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                }

            if pending:
                sla_days = int(pol_data.get("processing_days", 15))
                in_sla = all(
                    received_dt is not None
                    and _parse_ts(r.get("expected_by")) is not None
                    and received_dt <= _parse_ts(r.get("expected_by"))  # type: ignore[operator]
                    for r in pending
                )
                return {
                    "schema_version": OUTPUT_SCHEMA_VERSION,
                    "case_id": cid,
                    "assessment": {
                        "primary_issue": "refund_pending",
                        "case_status": "no_action" if in_sla else "action_required",
                        "confidence": 0.95 if in_sla else 0.75,
                    },
                    "affected_entities": {
                        "order_ids": [order_id],
                        "item_ids": [],
                        "seller_ids": [],
                        "payment_references": pay_refs,
                        "shipment_ids": [],
                    },
                    "claim_assessments": [
                        {
                            "claim_id": "primary_claim",
                            "verdict": "partially_supported" if in_sla else "supported",
                            "confidence": 0.95 if in_sla else 0.75,
                            "evidence_refs": refs,
                        }
                    ],
                    "root_cause_analysis": {
                        "ranked_causes": [
                            {
                                "cause_code": (
                                    f"REFUND_PENDING_WITHIN_{sla_days}D_SLA"
                                    if in_sla
                                    else "REFUND_SLA_BREACHED"
                                ),
                                "rank": 1,
                            }
                        ],
                        "responsible_parties": [
                            {"party_type": "payment_provider", "party_id": None}
                        ],
                    },
                    "evidence_refs": refs,
                    "data_conflicts": [],
                    "financial_resolution": {
                        "currency": "BRL",
                        "recommended_refund_brl": 0.0,
                        "refund_lines": [],
                    },
                    "resolution_actions": (
                        ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"]
                        if in_sla
                        else ["ESCALATE_OVERDUE_REFUND"]
                    ),
                }

        payments, pay_ref = await _run_payment_agent(cid, order_id, gateway, helper)
        for p in payments:
            if p.get("payment_reference"):
                valid_entities["payment_references"].add(p["payment_reference"])
        captured = [p for p in payments if p.get("status") == "captured"]
        total_captured = round(sum(float(p["payment_value"]) for p in captured), 2)
        _, pol_ref = await _run_policy_agent(
            cid, "refund", gateway, helper, "CANCELED_ORDER_REFUND"
        )
        refs = [order_ref, pay_ref, refund_ref, pol_ref]
        pay_refs = _unique(
            [str(p["payment_reference"]) for p in captured if p.get("payment_reference")]
        )
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "canceled_order_paid",
                "case_status": "action_required" if total_captured > 0 else "no_action",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": [],
                "seller_ids": [],
                "payment_references": pay_refs,
                "shipment_ids": [],
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "supported" if total_captured > 0 else "unsupported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "CANCELED_ORDER_CAPTURED_PAYMENT", "rank": 1}],
                "responsible_parties": [{"party_type": "platform", "party_id": None}],
            },
            "evidence_refs": refs,
            "data_conflicts": [],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": total_captured,
                "refund_lines": (
                    [
                        {
                            "reason_code": "CANCELED_ORDER_FULL_REFUND",
                            "amount_brl": total_captured,
                            "entity_id": order_id,
                        }
                    ]
                    if total_captured > 0
                    else []
                ),
            },
            "resolution_actions": (
                ["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"] if total_captured > 0 else ["NO_ACTION"]
            ),
        }

    if status == "unavailable":
        items, items_ref = await _fetch_order_items(
            cid, order_id, gateway, helper, "CHECK_UNAVAILABLE_ITEMS"
        )
        for it in items:
            if it.get("item_id"):
                valid_entities["item_ids"].add(it["item_id"])
            if it.get("seller_id"):
                valid_entities["seller_ids"].add(it["seller_id"])
        payments, pay_ref = await _run_payment_agent(cid, order_id, gateway, helper)
        for p in payments:
            if p.get("payment_reference"):
                valid_entities["payment_references"].add(p["payment_reference"])
        captured = [p for p in payments if p.get("status") == "captured"]
        total_captured = round(sum(float(p["payment_value"]) for p in captured), 2)
        _, pol_ref = await _run_policy_agent(
            cid, "refund", gateway, helper, "UNAVAILABLE_ORDER_REFUND"
        )
        refs = [order_ref, items_ref, pay_ref, pol_ref]
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "unavailable_order_paid",
                "case_status": "action_required" if total_captured > 0 else "no_action",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": _unique([str(i["item_id"]) for i in items if i.get("item_id")]),
                "seller_ids": _unique([str(i["seller_id"]) for i in items if i.get("seller_id")]),
                "payment_references": _unique(
                    [str(p["payment_reference"]) for p in captured if p.get("payment_reference")]
                ),
                "shipment_ids": [],
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "supported" if total_captured > 0 else "unsupported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "UNAVAILABLE_ORDER_CAPTURED_PAYMENT", "rank": 1}],
                "responsible_parties": [{"party_type": "platform", "party_id": None}],
            },
            "evidence_refs": refs,
            "data_conflicts": [],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": total_captured,
                "refund_lines": (
                    [
                        {
                            "reason_code": "UNAVAILABLE_ORDER_FULL_REFUND",
                            "amount_brl": total_captured,
                            "entity_id": order_id,
                        }
                    ]
                    if total_captured > 0
                    else []
                ),
            },
            "resolution_actions": (
                ["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"] if total_captured > 0 else ["NO_ACTION"]
            ),
        }

    return _build_insufficient_output(cid, f"UNHANDLED_ORDER_STATUS_{status}", [order_ref])


async def _solve_payment_complaint(
    case: dict[str, Any],
    order_id: str,
    order_data: dict[str, Any],
    order_ref: str,
    gateway: ResilientGateway,
    helper: _TraceHelper,
    valid_entities: dict[str, set[str]],
) -> dict[str, Any]:
    cid = case["case_id"]
    items, items_ref = await _fetch_order_items(
        cid, order_id, gateway, helper, "CHECK_ITEMS_FOR_PAYMENT"
    )
    for it in items:
        if it.get("item_id"):
            valid_entities["item_ids"].add(it["item_id"])
        if it.get("seller_id"):
            valid_entities["seller_ids"].add(it["seller_id"])

    payments, pay_ref = await _run_payment_agent(cid, order_id, gateway, helper)
    for p in payments:
        if p.get("payment_reference"):
            valid_entities["payment_references"].add(p["payment_reference"])

    _, pol_ref = await _run_policy_agent(
        cid, "payments", gateway, helper, "EVALUATE_PAYMENT_POLICY"
    )
    refs = [order_ref, items_ref, pay_ref, pol_ref]

    captured = [p for p in payments if p.get("status") == "captured"]
    expected_total = round(sum(float(i["price"]) + float(i["freight_value"]) for i in items), 2)
    paid_total = round(sum(float(p["payment_value"]) for p in captured), 2)
    duplicates = _find_duplicate_captures(captured)

    item_ids = _unique([str(i["item_id"]) for i in items if i.get("item_id")])
    seller_ids = _unique([str(i["seller_id"]) for i in items if i.get("seller_id")])
    pay_refs = _unique(
        [str(p["payment_reference"]) for p in captured if p.get("payment_reference")]
    )
    customer_id = order_data.get("customer_id") or case.get("customer_id")

    if duplicates:
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": round(float(p["payment_value"]), 2),
                "entity_id": str(p["payment_reference"]),
            }
            for p in duplicates
        ]
        total_refund = round(sum(line["amount_brl"] for line in refund_lines), 2)
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "duplicate_charge",
                "case_status": "action_required",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": item_ids,
                "seller_ids": seller_ids,
                "payment_references": pay_refs,
                "shipment_ids": [],
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "supported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "DUPLICATE_AUTHORIZATION_CAPTURE", "rank": 1}],
                "responsible_parties": [{"party_type": "payment_provider", "party_id": None}],
            },
            "evidence_refs": refs,
            "data_conflicts": [],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": total_refund,
                "refund_lines": refund_lines,
            },
            "resolution_actions": ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
        }

    overcharge = round(paid_total - expected_total, 2)
    if overcharge > 0.01:
        entity_id = pay_refs[0] if len(pay_refs) == 1 else order_id
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "payment_mismatch",
                "case_status": "action_required",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": item_ids,
                "seller_ids": seller_ids,
                "payment_references": pay_refs,
                "shipment_ids": [],
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "supported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "CAPTURED_EXCEEDS_ORDER_TOTAL", "rank": 1}],
                "responsible_parties": [{"party_type": "payment_provider", "party_id": None}],
            },
            "evidence_refs": refs,
            "data_conflicts": [],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": overcharge,
                "refund_lines": [
                    {
                        "reason_code": "PAYMENT_OVERCHARGE_REFUND",
                        "amount_brl": overcharge,
                        "entity_id": entity_id,
                    }
                ],
            },
            "resolution_actions": ["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
        }

    if len(captured) >= 2 and abs(paid_total - expected_total) <= 0.01:
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "valid_split_payment",
                "case_status": "no_action",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": item_ids,
                "seller_ids": seller_ids,
                "payment_references": pay_refs,
                "shipment_ids": [],
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "unsupported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "VALID_SPLIT_PAYMENT_MATCHES_TOTAL", "rank": 1}],
                "responsible_parties": [{"party_type": "customer", "party_id": customer_id}],
            },
            "evidence_refs": refs,
            "data_conflicts": [],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": 0.0,
                "refund_lines": [],
            },
            "resolution_actions": ["EXPLAIN_VALID_SPLIT_PAYMENT"],
        }

    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {
            "primary_issue": "unsupported_claim",
            "case_status": "no_action",
            "confidence": 0.9,
        },
        "affected_entities": {
            "order_ids": [order_id],
            "item_ids": item_ids,
            "seller_ids": seller_ids,
            "payment_references": pay_refs,
            "shipment_ids": [],
        },
        "claim_assessments": [
            {
                "claim_id": "primary_claim",
                "verdict": "unsupported",
                "confidence": 0.9,
                "evidence_refs": refs,
            }
        ],
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "PAYMENT_MATCHES_ORDER_TOTAL", "rank": 1}],
            "responsible_parties": [{"party_type": "customer", "party_id": customer_id}],
        },
        "evidence_refs": refs,
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 0.0,
            "refund_lines": [],
        },
        "resolution_actions": ["REJECT_PAYMENT_CLAIM"],
    }


async def _solve_delivery_complaint(
    case: dict[str, Any],
    order_id: str,
    order_data: dict[str, Any],
    order_ref: str,
    gateway: ResilientGateway,
    helper: _TraceHelper,
    valid_entities: dict[str, set[str]],
) -> dict[str, Any]:
    cid = case["case_id"]
    ship_data, ship_ref = await _run_shipment_agent(cid, order_id, gateway, helper)
    if not ship_data.get("found", True):
        return _build_insufficient_output(cid, "SHIPMENT_NOT_FOUND", [order_ref, ship_ref])

    if ship_data.get("shipment_id"):
        valid_entities["shipment_ids"].add(ship_data["shipment_id"])

    refs = [order_ref, ship_ref]
    data_conflicts: list[dict[str, Any]] = []

    order_del = order_data.get("order_delivered_customer_date")
    ship_del = ship_data.get("delivered_at")
    if order_del and ship_del and order_del != ship_del:
        _, ds_ref = await _run_policy_agent(
            cid, "data_sources", gateway, helper, "RESOLVE_DELIVERY_DATE_CONFLICT"
        )
        refs.append(ds_ref)
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )

    delivered_str = ship_del or order_del
    estimated_str = ship_data.get("estimated_delivery_date") or order_data.get(
        "order_estimated_delivery_date"
    )
    delivered_dt = _parse_ts(delivered_str)
    estimated_dt = _parse_ts(estimated_str)
    if delivered_dt is None or estimated_dt is None:
        return _build_insufficient_output(cid, "MISSING_DELIVERY_TIMESTAMPS", refs)

    _, late_pol_ref = await _run_policy_agent(
        cid, "late_delivery", gateway, helper, "CHECK_LATE_DELIVERY_POLICY"
    )
    refs.append(late_pol_ref)

    ship_ids = [str(ship_data["shipment_id"])] if ship_data.get("shipment_id") else []
    customer_id = order_data.get("customer_id") or case.get("customer_id")

    # Calendar-day comparison determines whether delivery was late.
    if delivered_dt.date() <= estimated_dt.date():
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": cid,
            "assessment": {
                "primary_issue": "unsupported_claim",
                "case_status": "no_action",
                "confidence": 0.95,
            },
            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": [],
                "seller_ids": [],
                "payment_references": [],
                "shipment_ids": ship_ids,
            },
            "claim_assessments": [
                {
                    "claim_id": "primary_claim",
                    "verdict": "unsupported",
                    "confidence": 0.95,
                    "evidence_refs": refs,
                }
            ],
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": "DELIVERED_ON_OR_BEFORE_ESTIMATE", "rank": 1}],
                "responsible_parties": [{"party_type": "customer", "party_id": customer_id}],
            },
            "evidence_refs": refs,
            "data_conflicts": data_conflicts,
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": 0.0,
                "refund_lines": [],
            },
            "resolution_actions": ["REJECT_COMPENSATION_CLAIM", "PROVIDE_DELIVERY_PROOF"],
        }

    items, items_ref = await _fetch_order_items(
        cid, order_id, gateway, helper, "CHECK_ITEMS_FREIGHT_AND_LIMIT"
    )
    refs.append(items_ref)
    for it in items:
        if it.get("item_id"):
            valid_entities["item_ids"].add(it["item_id"])
        if it.get("seller_id"):
            valid_entities["seller_ids"].add(it["seller_id"])

    item_ids = _unique([str(i["item_id"]) for i in items if i.get("item_id")])
    seller_ids = _unique([str(i["seller_id"]) for i in items if i.get("seller_id")])
    total_freight = round(sum(float(i["freight_value"]) for i in items), 2)

    handed_dt = _parse_ts(
        ship_data.get("handed_to_carrier_at") or order_data.get("order_delivered_carrier_date")
    )
    limit_dts = [_parse_ts(i.get("shipping_limit_date")) for i in items]
    valid_limits = [dt for dt in limit_dts if dt is not None]
    max_limit_dt = (
        max(valid_limits) if valid_limits else _parse_ts(ship_data.get("shipping_limit_date"))
    )

    if handed_dt is None or max_limit_dt is None:
        return _build_insufficient_output(cid, "MISSING_CARRIER_HANDOFF_TIMESTAMPS", refs)

    # Full timestamp comparison (date + time) assigns seller vs logistics responsibility.
    seller_late = handed_dt > max_limit_dt
    primary_issue = "late_delivery_seller" if seller_late else "late_delivery_logistics"
    cause_code = (
        "LATE_CARRIER_HANDOFF_BY_SELLER" if seller_late else "CARRIER_TRANSIT_DELAY"
    )
    responsible_parties = (
        [{"party_type": "seller", "party_id": sid} for sid in seller_ids]
        if seller_late and seller_ids
        else [{"party_type": "logistics_provider", "party_id": ship_data.get("carrier_id")}]
    )
    confidence = 0.92 if data_conflicts else 0.95

    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": "action_required",
            "confidence": confidence,
        },
        "affected_entities": {
            "order_ids": [order_id],
            "item_ids": item_ids,
            "seller_ids": seller_ids,
            "payment_references": [],
            "shipment_ids": ship_ids,
        },
        "claim_assessments": [
            {
                "claim_id": "primary_claim",
                "verdict": "supported",
                "confidence": confidence,
                "evidence_refs": refs,
            }
        ],
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": refs,
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": total_freight,
            "refund_lines": [
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": total_freight,
                    "entity_id": order_id,
                }
            ],
        },
        "resolution_actions": ["REFUND_FREIGHT", "NOTIFY_CUSTOMER"],
    }


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator + specialist-agent investigation workflow for a single complaint case."""
    cid = case["case_id"]
    helper = _TraceHelper(cid, trace)
    order_ids = list(case.get("referenced_order_ids") or [])
    if not order_ids:
        draft = _build_insufficient_output(cid, "NO_REFERENCED_ORDER_ID", [])
        helper.verify("NO_REFERENCED_ORDER_ID", [])
        return draft

    order_id = order_ids[0]
    valid_entities: dict[str, set[str]] = {
        "order_ids": set(),
        "item_ids": set(),
        "seller_ids": set(),
        "payment_references": set(),
        "shipment_ids": set(),
    }

    order_data, order_ref = await _run_order_agent(cid, order_id, gateway, helper)
    if not order_data.get("found", True):
        draft = _build_insufficient_output(cid, "ORDER_NOT_FOUND", [order_ref])
        return _verify_and_finalize(
            draft,
            case_id=cid,
            consumed_refs=helper.consumed_refs,
            valid_entities=valid_entities,
            helper=helper,
        )

    valid_entities["order_ids"].add(order_id)
    order_status = order_data.get("order_status")
    intent = _classify_intent(str(case.get("customer_message") or ""))

    if order_status in ("canceled", "unavailable"):
        draft = await _solve_non_delivered(
            case, order_id, order_data, order_ref, gateway, helper, valid_entities
        )
    elif intent == "payment":
        draft = await _solve_payment_complaint(
            case, order_id, order_data, order_ref, gateway, helper, valid_entities
        )
    elif intent == "delivery":
        draft = await _solve_delivery_complaint(
            case, order_id, order_data, order_ref, gateway, helper, valid_entities
        )
    else:
        # Fallback investigation on delivered order if message intent was ambiguous.
        payments, pay_ref = await _run_payment_agent(cid, order_id, gateway, helper)
        for p in payments:
            if p.get("payment_reference"):
                valid_entities["payment_references"].add(p["payment_reference"])
        if _find_duplicate_captures(payments) or len(payments) > 1:
            draft = await _solve_payment_complaint(
                case, order_id, order_data, order_ref, gateway, helper, valid_entities
            )
        else:
            draft = await _solve_delivery_complaint(
                case, order_id, order_data, order_ref, gateway, helper, valid_entities
            )

    return _verify_and_finalize(
        draft,
        case_id=cid,
        consumed_refs=helper.consumed_refs,
        valid_entities=valid_entities,
        helper=helper,
    )

"""In-process MCP Client tests for Bonus 1 (MCP Apps case-review server)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

from advanced.mcp_apps.server import REVIEW_URI, build_case_review_server


def _write_case(root: Path, case_id: str, *, unlinked_ref: str | None = None) -> None:
    outputs = root / "outputs"
    traces = root / "traces"
    outputs.mkdir(parents=True, exist_ok=True)
    traces.mkdir(parents=True, exist_ok=True)

    ref_used = "ev_MOCK_aaaaaaaaaaaaaaaaaaaa"
    refs = [ref_used] + ([unlinked_ref] if unlinked_ref else [])
    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {
            "primary_issue": "canceled_order_paid",
            "case_status": "action_required",
            "confidence": 0.95,
        },
        "affected_entities": {
            "order_ids": ["ord_1"],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": ["pay_1"],
            "shipment_ids": [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CANCELED_ORDER_CAPTURED_PAYMENT", "rank": 1}],
            "responsible_parties": [{"party_type": "platform", "party_id": None}],
        },
        "evidence_refs": refs,
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 50.0,
            "refund_lines": [
                {
                    "reason_code": "CANCELED_ORDER_FULL_REFUND",
                    "amount_brl": 50.0,
                    "entity_id": "ord_1",
                }
            ],
        },
        "resolution_actions": ["ISSUE_FULL_REFUND"],
    }
    (outputs / f"{case_id}.json").write_text(json.dumps(output), encoding="utf-8")

    events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_111111111111",
            "case_id": case_id,
            "event_type": "case_received",
            "occurred_at": "2026-12-10T10:00:00Z",
            "actor": "coordinator",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_222222222222",
            "case_id": case_id,
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T10:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": [ref_used],
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_333333333333",
            "case_id": case_id,
            "event_type": "case_finalized",
            "occurred_at": "2026-12-10T10:00:02Z",
            "actor": "coordinator",
        },
    ]
    with (traces / "trace.jsonl").open("a", encoding="utf-8") as handle:
        for ev in events:
            handle.write(json.dumps(ev) + "\n")


@pytest.mark.anyio
async def test_tools_metadata_and_ui_resource(tmp_path: Path) -> None:
    _write_case(tmp_path, "L3A_MOCK_001")
    server = build_case_review_server(tmp_path)

    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert "review_case" in tools
        assert "flag_case" in tools
        assert "list_cases" in tools
        assert "list_flagged" in tools

        review_meta = (tools["review_case"].meta or {}).get("ui", {})
        assert review_meta.get("resourceUri") == REVIEW_URI

        flag_meta = (tools["flag_case"].meta or {}).get("ui", {})
        assert flag_meta.get("resourceUri") == REVIEW_URI
        assert flag_meta.get("visibility") == ["app"]

        res = await client.read_resource(REVIEW_URI)
        content = res.contents[0]
        assert content.mime_type == APP_MIME_TYPE
        assert "window.parent" in content.text
        assert "innerHTML" not in content.text


@pytest.mark.anyio
async def test_review_case_detects_unlinked_evidence_and_rejects_traversal(tmp_path: Path) -> None:
    unlinked = "ev_MOCK_bbbbbbbbbbbbbbbbbbbb"
    _write_case(tmp_path, "L3A_MOCK_002", unlinked_ref=unlinked)
    server = build_case_review_server(tmp_path)

    async with Client(server) as client:
        res = await client.call_tool("review_case", {"case_id": "L3A_MOCK_002"})
        assert res.content and "L3A_MOCK_002" in res.content[0].text
        sc = res.structured_content
        assert sc is not None
        assert sc["unlinked_evidence_count"] == 1
        by_ref = {item["evidence_ref"]: item for item in sc["evidence_refs"]}
        assert by_ref["ev_MOCK_aaaaaaaaaaaaaaaaaaaa"]["linked"] is True
        assert by_ref["ev_MOCK_aaaaaaaaaaaaaaaaaaaa"]["consumed_by"] == "order-agent"
        assert by_ref[unlinked]["linked"] is False
        assert by_ref[unlinked]["consumed_by"] == "không liên kết"

        bad = await client.call_tool("review_case", {"case_id": "../secrets"})
        assert bad.is_error is True


@pytest.mark.anyio
async def test_flag_case_is_idempotent_and_does_not_modify_outputs(tmp_path: Path) -> None:
    _write_case(tmp_path, "L3A_MOCK_003")
    output_file = tmp_path / "outputs" / "L3A_MOCK_003.json"
    before_bytes = output_file.read_bytes()
    flags_path = tmp_path / "review" / "flags.jsonl"
    server = build_case_review_server(tmp_path, flags_path=flags_path)

    async with Client(server) as client:
        first = await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_003", "reason_code": "MANUAL_REVIEW_NEEDED"}
        )
        second = await client.call_tool(
            "flag_case", {"case_id": "L3A_MOCK_003", "reason_code": "MANUAL_REVIEW_NEEDED"}
        )
        assert first.structured_content["duplicate"] is False
        assert second.structured_content["duplicate"] is True

        listed = await client.call_tool("list_flagged", {})
        flags = listed.structured_content["flags"]
        assert len(flags) == 1
        assert flags[0]["case_id"] == "L3A_MOCK_003"
        assert flags[0]["reason_code"] == "MANUAL_REVIEW_NEEDED"

    lines = flags_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert output_file.read_bytes() == before_bytes

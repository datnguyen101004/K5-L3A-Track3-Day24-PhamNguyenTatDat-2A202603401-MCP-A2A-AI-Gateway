"""Tests for Bonus 2: AG-UI SSE event ordering, JSON Patch state, follow-up chat, and errors."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from advanced.ag_ui.app import create_app
from student_agent.simulation import SimulatedEvidenceGateway


class _CaseAwareSimGateway(SimulatedEvidenceGateway):
    """Offline mock gateway serving realistic data for one L3A case."""

    def __init__(self, order_id: str) -> None:
        super().__init__()
        self._order_id = order_id

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == "get_order":
            data = {
                "order_id": self._order_id,
                "customer_id": "cust_1",
                "order_status": "canceled",
            }
            return self._wrap("order", data)
        if tool_name == "get_refunds":
            return self._wrap("refund", {"order_id": self._order_id, "found": True, "refunds": []})
        if tool_name == "get_payments":
            return self._wrap(
                "payment",
                {
                    "order_id": self._order_id,
                    "found": True,
                    "payments": [
                        {
                            "payment_reference": "pay_sim_1",
                            "authorization_id": "auth_1",
                            "payment_value": 56.47,
                            "status": "captured",
                        }
                    ],
                },
            )
        if tool_name == "get_policy":
            return self._wrap(
                "policy",
                {
                    "topic": arguments.get("topic", "refund"),
                    "canceled_or_unavailable_after_payment": "Refund full captured amount.",
                },
            )
        return await super().call(tool_name, case_id=case_id, **arguments)

    @staticmethod
    def _wrap(domain: str, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": f"ev_SIM_{domain}_12345678901234567890",
            "result_hash": "sha256:" + "a" * 64,
            "domain": domain,
            "data": data,
        }


def _parse_sse(body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in body.split("\n\n"):
        for line in frame.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _apply_patch(state: dict[str, Any], ops: list[dict[str, Any]]) -> None:
    for op in ops:
        parts = [p for p in op["path"].split("/") if p]
        if op["op"] == "add" and parts == ["timeline", "-"]:
            state["timeline"].append(op["value"])
        elif op["op"] == "replace" and len(parts) == 1:
            state[parts[0]] = copy.deepcopy(op["value"])


@pytest.mark.anyio
async def test_ag_ui_event_order_state_reconstruction_and_followup_chat(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    first_case = json.loads((root / "inputs" / "L3A_MOCK_001.json").read_text(encoding="utf-8"))
    cid = first_case["case_id"]
    oid = first_case["referenced_order_ids"][0]

    app = create_app(
        root,
        gateway_factory=lambda: _CaseAwareSimGateway(oid),
        trace_path=tmp_path / "agui-trace.jsonl",
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/agent",
            json={
                "threadId": "thread_test_1",
                "runId": "run_1",
                "state": {},
                "messages": [{"id": "m1", "role": "user", "content": f"Investigate {cid}"}],
                "tools": [],
                "context": [],
                "forwardedProps": {"case_id": cid, "mode": "investigate"},
            },
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.text)

        # 1. Ordering: RUN_STARTED first, RUN_FINISHED last, no RUN_ERROR.
        assert events[0]["type"] == "RUN_STARTED"
        assert events[-1]["type"] == "RUN_FINISHED"
        assert all(e["type"] != "RUN_ERROR" for e in events)

        # Tool call lifecycle check: each toolCallId has START, ARGS, END, RESULT.
        tool_seqs: dict[str, list[str]] = {}
        for ev in events:
            if ev["type"].startswith("TOOL_CALL_"):
                tool_seqs.setdefault(ev["toolCallId"], []).append(ev["type"])
        assert tool_seqs
        for seq in tool_seqs.values():
            assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

        # Text message lifecycle check.
        msg_seqs: dict[str, list[str]] = {}
        for ev in events:
            if ev["type"].startswith("TEXT_MESSAGE_"):
                msg_seqs.setdefault(ev["messageId"], []).append(ev["type"])
        for seq in msg_seqs.values():
            assert seq[0] == "TEXT_MESSAGE_START"
            assert seq[-1] == "TEXT_MESSAGE_END"
            assert all(t == "TEXT_MESSAGE_CONTENT" for t in seq[1:-1])

        # Step start/finish pairing.
        step_balance: dict[str, int] = {}
        for ev in events:
            if ev["type"] == "STEP_STARTED":
                step_balance[ev["stepName"]] = step_balance.get(ev["stepName"], 0) + 1
            elif ev["type"] == "STEP_FINISHED":
                step_balance[ev["stepName"]] = step_balance.get(ev["stepName"], 0) - 1
                assert step_balance[ev["stepName"]] >= 0
        assert all(v == 0 for v in step_balance.values())

        # 2. Reconstruct state from STATE_SNAPSHOT + STATE_DELTA.
        snapshots = [e["snapshot"] for e in events if e["type"] == "STATE_SNAPSHOT"]
        assert len(snapshots) == 1
        state = copy.deepcopy(snapshots[0])
        for ev in events:
            if ev["type"] == "STATE_DELTA":
                _apply_patch(state, ev["delta"])
        assert state["status"] == "done"
        assert state["output"]["case_id"] == cid
        ev_types = {t["event_type"] for t in state["timeline"]}
        assert {
            "case_received",
            "task_assigned",
            "handoff",
            "verification_completed",
            "case_finalized",
        }.issubset(ev_types)

        # 3. Follow-up question in the same threadId answered from stored output.
        chat_resp = await client.post(
            "/api/agent",
            json={
                "threadId": "thread_test_1",
                "runId": "run_2",
                "state": state,
                "messages": [{"id": "m2", "role": "user", "content": "hoàn bao nhiêu?"}],
                "tools": [],
                "context": [],
                "forwardedProps": {"case_id": cid, "mode": "chat"},
            },
        )
        chat_events = _parse_sse(chat_resp.text)
        assert chat_events[0]["type"] == "RUN_STARTED"
        assert chat_events[-1]["type"] == "RUN_FINISHED"
        reply_text = "".join(
            e["delta"] for e in chat_events if e["type"] == "TEXT_MESSAGE_CONTENT"
        )
        assert "56.47" in reply_text


@pytest.mark.anyio
async def test_ag_ui_solver_exception_emits_run_error_and_stops(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]

    async def broken_solver(*_: Any, **__: Any) -> dict[str, Any]:
        raise NotImplementedError("boom in solver")

    app = create_app(
        root,
        solver=broken_solver,
        gateway_factory=lambda: _CaseAwareSimGateway("ord_x"),
        trace_path=tmp_path / "agui-trace.jsonl",
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/agent",
            json={
                "threadId": "thread_err",
                "runId": "run_err",
                "state": {},
                "messages": [{"id": "m1", "role": "user", "content": "Investigate L3A_MOCK_001"}],
                "tools": [],
                "context": [],
                "forwardedProps": {"case_id": "L3A_MOCK_001", "mode": "investigate"},
            },
        )
        events = _parse_sse(resp.text)
        assert events[0]["type"] == "RUN_STARTED"
        assert events[-1]["type"] == "RUN_ERROR"
        assert "NotImplementedError" in events[-1]["message"]
        assert all(e["type"] != "RUN_FINISHED" for e in events)

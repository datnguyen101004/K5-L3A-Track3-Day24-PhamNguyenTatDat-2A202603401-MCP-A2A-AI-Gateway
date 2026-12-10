"""AG-UI streaming backend wrapping ``solve_case`` without modifying it."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

_CASE_RE = re.compile(r"\b([A-Z0-9][A-Z0-9_-]{2,63})\b")
_INDEX_PATH = Path(__file__).with_name("index.html")


class ObservingGateway:
    """Transparent wrapper around ResilientGateway emitting AG-UI TOOL_CALL_* events."""

    def __init__(self, inner: Any, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._inner = inner
        self._queue = queue

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=call_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        finally:
            self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))

        data = evidence.get("data") or {}
        summary = {
            "evidence_ref": evidence.get("evidence_ref"),
            "domain": evidence.get("domain"),
            "found": data.get("found", True),
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{call_id}",
                tool_call_id=call_id,
                content=json.dumps(summary, ensure_ascii=False),
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> Any:
        call_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=call_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        try:
            outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        finally:
            self._queue.put_nowait(ToolCallEndEvent(tool_call_id=call_id))

        if outcome.ok and outcome.evidence:
            ev = outcome.evidence
            summary = {
                "evidence_ref": ev.get("evidence_ref"),
                "domain": ev.get("domain"),
                "found": (ev.get("data") or {}).get("found", True),
            }
        else:
            summary = {"ok": False, "error_kind": str(outcome.error_kind)}
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{call_id}",
                tool_call_id=call_id,
                content=json.dumps(summary, ensure_ascii=False),
            )
        )
        return outcome

    def forget_case(self, case_id: str) -> None:
        if hasattr(self._inner, "forget_case"):
            self._inner.forget_case(case_id)

    @property
    def stats(self) -> Any:
        return getattr(self._inner, "stats", None)


class ObservingTrace:
    """Wraps TraceWriter (writing to traces/agui-trace.jsonl) and emits STEP_* + STATE_DELTA."""

    def __init__(self, writer: TraceWriter, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._writer = writer
        self._queue = queue

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._writer.emit(**kwargs)
        event_type = event["event_type"]
        if event_type == "task_assigned" and event.get("target"):
            self._queue.put_nowait(StepStartedEvent(step_name=str(event["target"])))
        elif event_type == "handoff" and event.get("actor"):
            self._queue.put_nowait(StepFinishedEvent(step_name=str(event["actor"])))
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": event}]
            )
        )
        return event


def _summarize_output(output: dict[str, Any]) -> str:
    a = output.get("assessment") or {}
    fin = output.get("financial_resolution") or {}
    parties = (output.get("root_cause_analysis") or {}).get("responsible_parties") or []
    party_str = ", ".join(
        f"{p.get('party_type')}:{p.get('party_id') or 'none'}" for p in parties
    ) or "unknown"
    refs = output.get("evidence_refs") or []
    return (
        f"Kết luận {output.get('case_id')}: {a.get('primary_issue')} "
        f"(trạng thái: {a.get('case_status')}, confidence: {a.get('confidence')}). "
        f"Hoàn tiền: {fin.get('recommended_refund_brl', 0)} {fin.get('currency', 'BRL')}. "
        f"Bên chịu trách nhiệm: {party_str}. Số evidence trích dẫn: {len(refs)}."
    )


def answer_from_output(question: str, output: dict[str, Any]) -> str:
    """Answer follow-up questions strictly from the finalized case output."""
    q = question.lower()
    cid = output.get("case_id", "")
    a = output.get("assessment") or {}
    fin = output.get("financial_resolution") or {}
    parties = (output.get("root_cause_analysis") or {}).get("responsible_parties") or []
    refs = output.get("evidence_refs") or []
    conflicts = output.get("data_conflicts") or []
    answers: list[str] = []

    if any(k in q for k in ("hoàn", "tiền", "bao nhiêu", "refund", "amount", "brl")):
        lines = fin.get("refund_lines") or []
        line_desc = ", ".join(
            f"{ln.get('reason_code')}: {ln.get('amount_brl')} BRL ({ln.get('entity_id')})"
            for ln in lines
        )
        answers.append(
            f"Case {cid} đề xuất hoàn {fin.get('recommended_refund_brl', 0)} BRL"
            + (f" ({line_desc})." if line_desc else " (không phát sinh hoàn tiền).")
        )

    if any(k in q for k in ("ai", "chịu trách nhiệm", "bên nào", "responsible", "party")):
        party_desc = ", ".join(
            f"{p.get('party_type')}" + (f" ({p.get('party_id')})" if p.get("party_id") else "")
            for p in parties
        )
        answers.append(f"Bên chịu trách nhiệm của case {cid}: {party_desc or 'unknown'}.")

    if any(k in q for k in ("bằng chứng", "evidence", "ref", "nguồn")):
        answers.append(f"Case {cid} trích dẫn {len(refs)} evidence_ref: {', '.join(refs)}.")

    if any(k in q for k in ("xung đột", "conflict", "lệch")):
        if not conflicts:
            answers.append(f"Case {cid} không có xung đột dữ liệu giữa các nguồn.")
        else:
            desc = "; ".join(
                f"{c.get('field')} ({'/'.join(c.get('sources') or [])}"
                f" -> chọn {c.get('selected_source')})"
                for c in conflicts
            )
            answers.append(f"Case {cid} có xung đột dữ liệu: {desc}.")

    if any(k in q for k in ("hành động", "xử lý", "action")):
        actions = ", ".join(output.get("resolution_actions") or [])
        answers.append(f"Hành động đề xuất cho {cid}: {actions or 'không có'}.")

    if answers:
        return " ".join(answers)

    return (
        f"Thông tin từ kết quả {cid}: primary_issue={a.get('primary_issue')}, "
        f"case_status={a.get('case_status')}, confidence={a.get('confidence')}, "
        f"refund={fin.get('recommended_refund_brl', 0)} BRL."
    )


def _extract_case_id(run_input: RunAgentInput, known_ids: set[str]) -> str | None:
    props = run_input.forwarded_props or {}
    if isinstance(props, dict) and props.get("case_id"):
        cid = str(props["case_id"])
        if CASE_ID_PATTERN.fullmatch(cid):
            return cid
    if run_input.messages:
        last = run_input.messages[-1]
        content = getattr(last, "content", "")
        if isinstance(content, str):
            for match in _CASE_RE.findall(content):
                if match in known_ids:
                    return match
    return None


def _last_user_text(run_input: RunAgentInput) -> str:
    if not run_input.messages:
        return ""
    for msg in reversed(run_input.messages):
        if getattr(msg, "role", None) == "user":
            content = getattr(msg, "content", "")
            if isinstance(content, str):
                return content
    return ""


def create_app(
    root: Path | None = None,
    *,
    solver: Callable[..., Any] = solve_case,
    gateway_factory: Callable[[], Any] | None = None,
    trace_path: Path | None = None,
) -> Starlette:
    """Create the AG-UI Starlette application."""
    repo_root = (root or Path.cwd()).resolve()
    contracts = Contracts(repo_root / "contracts" / "schemas")
    agui_trace_path = (trace_path or (repo_root / "traces" / "agui-trace.jsonl")).resolve()
    thread_outputs: dict[str, dict[str, Any]] = {}

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(_INDEX_PATH.read_text(encoding="utf-8"))

    async def api_cases(_: Request) -> JSONResponse:
        case_set = load_case_set(repo_root)
        return JSONResponse({"case_ids": list(case_set.case_ids)})

    async def agent_endpoint(request: Request) -> StreamingResponse:
        payload = await request.json()
        run_input = RunAgentInput.model_validate(payload)
        encoder = EventEncoder(accept=request.headers.get("accept"))
        case_set = load_case_set(repo_root)
        known_ids = set(case_set.case_ids)
        requested_case_id = _extract_case_id(run_input, known_ids)
        question = _last_user_text(run_input)

        async def event_stream() -> AsyncIterator[str]:
            yield encoder.encode(
                RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
            )

            # Follow-up chat mode on an existing thread when no new case_id is requested.
            existing_output = thread_outputs.get(run_input.thread_id)
            if existing_output is not None and (
                not requested_case_id or requested_case_id == existing_output.get("case_id")
            ) and not (
                isinstance(run_input.forwarded_props, dict)
                and run_input.forwarded_props.get("mode") == "investigate"
            ):
                reply = answer_from_output(question, existing_output)
                msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=reply))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(
                    RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
                )
                return

            cid = requested_case_id or case_set.case_ids[0]
            if cid not in case_set.cases:
                yield encoder.encode(RunErrorEvent(message=f"Unknown case_id: {cid}"))
                return

            case = case_set.cases[cid]
            initial_state = {
                "case_id": cid,
                "status": "running",
                "timeline": [],
                "output": None,
            }
            yield encoder.encode(StateSnapshotEvent(snapshot=initial_state))

            queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
            writer = TraceWriter(agui_trace_path, contracts)
            obs_trace = ObservingTrace(writer, queue)

            async def _run_solver() -> dict[str, Any]:
                obs_trace.emit(case_id=cid, event_type="case_received", actor="coordinator")
                if gateway_factory is not None:
                    raw = gateway_factory()
                    gw = raw if hasattr(raw, "try_call") else ResilientGateway(raw)
                    obs_gw = ObservingGateway(gw, queue)
                    try:
                        output = await solver(case, obs_gw, obs_trace)
                    finally:
                        obs_gw.forget_case(cid)
                else:
                    settings = Settings.load(repo_root)
                    async with connect_gateway(
                        settings.mcp_endpoint, settings.team_api_key, contracts
                    ) as raw:
                        gw = ResilientGateway(raw)
                        obs_gw = ObservingGateway(gw, queue)
                        try:
                            output = await solver(case, obs_gw, obs_trace)
                        finally:
                            obs_gw.forget_case(cid)
                obs_trace.emit(case_id=cid, event_type="case_finalized", actor="coordinator")
                return output

            task: asyncio.Task[dict[str, Any]] = asyncio.create_task(_run_solver())
            task.add_done_callback(lambda _: queue.put_nowait(None))

            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield encoder.encode(item)

                output = await task
                contracts.validate_output(output, f"agui/{cid}.json")
                thread_outputs[run_input.thread_id] = output

                yield encoder.encode(
                    StateDeltaEvent(
                        delta=[
                            {"op": "replace", "path": "/output", "value": output},
                            {"op": "replace", "path": "/status", "value": "done"},
                        ]
                    )
                )
                msg_id = f"msg_{uuid.uuid4().hex[:10]}"
                summary = _summarize_output(output)
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=summary))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(
                    RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
                )
            except asyncio.CancelledError:
                if not task.done():
                    task.cancel()
                raise
            except Exception as exc:  # noqa: BLE001
                if not task.done():
                    task.cancel()
                yield encoder.encode(
                    RunErrorEvent(message=f"{type(exc).__name__}: {exc}")
                )
                return
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/cases", api_cases),
            Route("/api/agent", agent_endpoint, methods=["POST"]),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AG-UI live timeline and chat server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8013)
    args = parser.parse_args()
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

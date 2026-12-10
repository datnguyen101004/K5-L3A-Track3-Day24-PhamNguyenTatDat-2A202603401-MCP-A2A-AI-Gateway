"""MCP Apps `case-review` server (Bonus 1).

Reads only ``outputs/`` and ``traces/trace.jsonl``; never touches Evidence Gateway
or modifies ``outputs/``. Flags are appended idempotently to ``review/flags.jsonl``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

REVIEW_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
_HTML_PATH = Path(__file__).with_name("review.html")


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(f"invalid reason_code: {reason_code!r}")
    return reason_code


def _load_trace_events(trace_path: Path, case_id: str) -> list[dict[str, Any]]:
    if not trace_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    with trace_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            raw = line.strip()
            if not raw:
                continue
            item = json.loads(raw)
            if item.get("case_id") == case_id:
                events.append(item)
    return events


def _load_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.is_file():
        return []
    flags: list[dict[str, Any]] = []
    with flags_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            raw = line.strip()
            if raw:
                flags.append(json.loads(raw))
    return flags


def build_case_review_server(
    root: Path | None = None, *, flags_path: Path | None = None
) -> MCPServer:
    """Construct the read-only ``case-review`` MCP server with MCP Apps UI."""
    repo_root = (root or Path.cwd()).resolve()
    outputs_dir = repo_root / "outputs"
    trace_path = repo_root / "traces" / "trace.jsonl"
    resolved_flags = (flags_path or (repo_root / "review" / "flags.jsonl")).resolve()

    apps = Apps()
    apps.add_html_resource(
        REVIEW_URI,
        _HTML_PATH.read_text(encoding="utf-8"),
        name="case-review-ui",
        title="Case Review UI",
        description="Read-only inspection and flagging screen for Day 24 outputs and traces.",
        prefers_border=True,
    )

    @apps.tool(
        resource_uri=REVIEW_URI,
        description="Inspect a case output, trace timeline, and evidence consumption linkage.",
    )
    def review_case(case_id: str) -> CallToolResult:
        cid = _validate_case_id(case_id)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if output_file.parent != outputs_dir.resolve() or not output_file.is_file():
            raise ValueError(f"output not found for case_id {cid!r}")

        output = json.loads(output_file.read_text(encoding="utf-8"))
        events = _load_trace_events(trace_path, cid)

        consumed_by: dict[str, list[str]] = {}
        for ev in events:
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor") or "unknown")
                for ref in ev.get("evidence_refs") or []:
                    consumed_by.setdefault(str(ref), [])
                    if actor not in consumed_by[str(ref)]:
                        consumed_by[str(ref)].append(actor)

        evidence_links: list[dict[str, Any]] = []
        unlinked_count = 0
        for ref in output.get("evidence_refs") or []:
            actors = consumed_by.get(str(ref), [])
            linked = bool(actors)
            if not linked:
                unlinked_count += 1
            evidence_links.append(
                {
                    "evidence_ref": str(ref),
                    "linked": linked,
                    "consumed_by": ", ".join(actors) if actors else "không liên kết",
                }
            )

        timeline = [
            {
                "occurred_at": ev.get("occurred_at"),
                "actor": ev.get("actor"),
                "event_type": ev.get("event_type"),
                "target": ev.get("target"),
                "decision_code": ev.get("decision_code"),
                "tool_name": ev.get("tool_name"),
            }
            for ev in events
        ]

        assessment = output.get("assessment") or {}
        financial = output.get("financial_resolution") or {}
        root_cause = output.get("root_cause_analysis") or {}
        responsible_parties = root_cause.get("responsible_parties") or []
        data_conflicts = output.get("data_conflicts") or []

        structured: dict[str, Any] = {
            "case_id": cid,
            "assessment": assessment,
            "financial_resolution": financial,
            "responsible_parties": responsible_parties,
            "data_conflicts": data_conflicts,
            "timeline": timeline,
            "evidence_refs": evidence_links,
            "unlinked_evidence_count": unlinked_count,
        }

        summary = (
            f"Case {cid}: primary_issue={assessment.get('primary_issue')}, "
            f"status={assessment.get('case_status')}, "
            f"confidence={assessment.get('confidence')}, "
            f"refund={financial.get('recommended_refund_brl')} BRL, "
            f"evidence={len(evidence_links)} (unlinked={unlinked_count}), "
            f"trace_events={len(timeline)}."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=summary)],
            structured_content=structured,
        )

    @apps.tool(
        resource_uri=REVIEW_URI,
        visibility=["app"],
        description="Flag a case for manual follow-up (UI-only, idempotent).",
    )
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        cid = _validate_case_id(case_id)
        code = _validate_reason_code(reason_code)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if not output_file.is_file():
            raise ValueError(f"cannot flag unknown case_id {cid!r}")

        existing = _load_flags(resolved_flags)
        for entry in existing:
            if entry.get("case_id") == cid and entry.get("reason_code") == code:
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=f"Flag already exists for {cid} ({code}).",
                        )
                    ],
                    structured_content={**entry, "duplicate": True},
                )

        resolved_flags.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "case_id": cid,
            "reason_code": code,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        with resolved_flags.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

        return CallToolResult(
            content=[TextContent(type="text", text=f"Flagged {cid} with {code}.")],
            structured_content={**record, "duplicate": False},
        )

    server = MCPServer(
        "case-review",
        instructions="Read-only MCP Apps server for reviewing Day 24 case outputs and traces.",
        extensions=[apps],
    )

    @server.tool(description="List solved case IDs available in outputs/.")
    def list_cases() -> dict[str, Any]:
        if not outputs_dir.is_dir():
            return {"cases": []}
        cases: list[dict[str, Any]] = []
        for path in sorted(outputs_dir.glob("*.json")):
            if not CASE_ID_PATTERN.fullmatch(path.stem):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            assessment = data.get("assessment") or {}
            fin = data.get("financial_resolution") or {}
            cases.append(
                {
                    "case_id": path.stem,
                    "primary_issue": assessment.get("primary_issue"),
                    "case_status": assessment.get("case_status"),
                    "confidence": assessment.get("confidence"),
                    "recommended_refund_brl": fin.get("recommended_refund_brl", 0.0),
                    "has_conflict": bool(data.get("data_conflicts")),
                }
            )
        return {"cases": cases}

    @server.tool(description="List all flagged cases recorded in review/flags.jsonl.")
    def list_flagged() -> dict[str, Any]:
        return {"flags": _load_flags(resolved_flags)}

    return server


if __name__ == "__main__":
    build_case_review_server().run()

"""Minimal local MCP Apps Host for demonstrating ``case-review`` in a browser."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from advanced.mcp_apps.server import REVIEW_URI, build_case_review_server

HOST_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>MCP Apps Host · Case Review</title>
  <style>
    body {
      margin: 0; font-family: "Segoe UI", system-ui, sans-serif;
      background: #eef2f7; color: #162033;
    }
    .layout { display: grid; grid-template-columns: 300px 1fr; min-height: 100vh; }
    .sidebar {
      background: #fff; border-right: 1px solid #d9e1ec;
      padding: 16px; overflow-y: auto; max-height: 100vh;
    }
    .main { padding: 16px; display: flex; flex-direction: column; gap: 12px; }
    h1 { font-size: 16px; margin: 0 0 8px 0; }
    h2 { font-size: 12px; text-transform: uppercase; color: #5b667a; margin: 14px 0 6px 0; }
    .case-btn {
      display: block; width: 100%; text-align: left; padding: 8px 10px; margin-bottom: 6px;
      background: #f8fafd; border: 1px solid #dce3ee;
      border-radius: 8px; cursor: pointer; font: inherit;
    }
    .case-btn.active { background: #e8f0fe; border-color: #2558b8; font-weight: 600; }
    .sub { display: block; font-size: 11px; color: #5b667a; margin-top: 2px; }
    iframe {
      width: 100%; min-height: 680px; border: 1px solid #d9e1ec;
      border-radius: 10px; background: #fff;
    }
    .flag-item {
      font-size: 12px; padding: 6px 8px; background: #fff4df;
      border-radius: 6px; margin-bottom: 5px;
    }
  </style>
</head>
<body>
  <div class="layout">
    <aside class="sidebar">
      <h1>MCP Apps Host</h1>
      <div class="sub">Server: <code>case-review</code> · Resource: <code>ui://case-review/review.html</code></div>
      <h2>Danh sách Case</h2>
      <div id="caseList"></div>
      <h2>Đã đánh dấu (flags.jsonl)</h2>
      <div id="flagList"></div>
    </aside>
    <main class="main">
      <iframe id="appFrame" sandbox="allow-scripts allow-forms"></iframe>
    </main>
  </div>
  <script>
    (function () {
      const frame = document.getElementById("appFrame");
      let activeCaseId = "";
      let frameReady = false;
      let pendingToolResult = null;

      function clearNode(node) {
        while (node.firstChild) node.removeChild(node.firstChild);
      }

      async function refreshFlags() {
        const res = await fetch("/api/flags");
        const data = await res.json();
        const box = document.getElementById("flagList");
        clearNode(box);
        const flags = data.flags || [];
        if (!flags.length) {
          const d = document.createElement("div");
          d.className = "sub";
          d.textContent = "Chưa có case nào bị flag.";
          box.appendChild(d);
          return;
        }
        flags.forEach((f) => {
          const item = document.createElement("div");
          item.className = "flag-item";
          item.textContent = `${f.case_id} · ${f.reason_code}`;
          box.appendChild(item);
        });
      }

      function pushToFrame(toolInputArgs, toolResult) {
        if (!frameReady) {
          pendingToolResult = { toolInputArgs, toolResult };
          return;
        }
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-input",
          params: { arguments: toolInputArgs }
        }, "*");
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-result",
          params: toolResult
        }, "*");
      }

      async function openCase(caseId) {
        activeCaseId = caseId;
        document.querySelectorAll(".case-btn").forEach((btn) => {
          btn.classList.toggle("active", btn.dataset.caseId === caseId);
        });
        const res = await fetch(`/api/review/${encodeURIComponent(caseId)}`);
        const result = await res.json();
        pushToFrame({ case_id: caseId }, result);
      }

      window.addEventListener("message", async (event) => {
        if (event.source !== frame.contentWindow) return;
        const msg = event.data;
        if (!msg || msg.jsonrpc !== "2.0") return;

        if (msg.method === "ui/initialize" && msg.id !== undefined) {
          frame.contentWindow.postMessage({
            jsonrpc: "2.0",
            id: msg.id,
            result: { protocolVersion: "2026-01-26", hostCapabilities: {} }
          }, "*");
        } else if (msg.method === "ui/notifications/initialized") {
          frameReady = true;
          if (pendingToolResult) {
            const p = pendingToolResult;
            pendingToolResult = null;
            pushToFrame(p.toolInputArgs, p.toolResult);
          }
        } else if (msg.method === "ui/notifications/size-changed") {
          const h = (msg.params && msg.params.height) || 680;
          frame.style.height = Math.max(540, h + 16) + "px";
        } else if (msg.method === "tools/call" && msg.id !== undefined) {
          try {
            const resp = await fetch("/api/tools/call", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(msg.params || {})
            });
            const data = await resp.json();
            frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: data }, "*");
            await refreshFlags();
          } catch (err) {
            frame.contentWindow.postMessage({
              jsonrpc: "2.0",
              id: msg.id,
              error: { code: -32000, message: err.message }
            }, "*");
          }
        }
      });

      (async function boot() {
        const uiRes = await fetch("/api/ui-resource");
        const uiHtml = await uiRes.text();
        frame.srcdoc = uiHtml;

        const casesRes = await fetch("/api/cases");
        const casesData = await casesRes.json();
        const box = document.getElementById("caseList");
        const list = casesData.cases || [];
        list.slice(0, 30).forEach((c) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "case-btn";
          btn.dataset.caseId = c.case_id;
          btn.textContent = `${c.case_id} · ${c.primary_issue}`;
          const sub = document.createElement("span");
          sub.className = "sub";
          sub.textContent =
            `${c.case_status} | conf=${c.confidence} | refund=${c.recommended_refund_brl} BRL` +
            (c.has_conflict ? " | CONFLICT" : "");
          btn.appendChild(sub);
          btn.addEventListener("click", () => openCase(c.case_id));
          box.appendChild(btn);
        });
        await refreshFlags();
        if (list.length) {
          await openCase(list[0].case_id);
        }
      })();
    })();
  </script>
</body>
</html>
"""


def create_host_app(root: Path | None = None) -> Starlette:
    repo_root = (root or Path.cwd()).resolve()
    mcp_server = build_case_review_server(repo_root)

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML)

    async def ui_resource(_: Request) -> HTMLResponse:
        async with Client(mcp_server) as client:
            res = await client.read_resource(REVIEW_URI)
            html = res.contents[0].text  # type: ignore[union-attr]
        return HTMLResponse(html)

    async def api_cases(_: Request) -> JSONResponse:
        async with Client(mcp_server) as client:
            res = await client.call_tool("list_cases", {})
        return JSONResponse(res.structured_content or json.loads(res.content[0].text))  # type: ignore[union-attr]

    async def api_flags(_: Request) -> JSONResponse:
        async with Client(mcp_server) as client:
            res = await client.call_tool("list_flagged", {})
        return JSONResponse(res.structured_content or json.loads(res.content[0].text))  # type: ignore[union-attr]

    async def api_review(request: Request) -> JSONResponse:
        case_id = request.path_params["case_id"]
        async with Client(mcp_server) as client:
            res = await client.call_tool("review_case", {"case_id": case_id})
        return JSONResponse(res.model_dump(by_alias=True, exclude_none=True))

    async def api_tool_call(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        name = str(body.get("name") or "")
        args = dict(body.get("arguments") or {})
        async with Client(mcp_server) as client:
            res = await client.call_tool(name, args)
        return JSONResponse(res.model_dump(by_alias=True, exclude_none=True))

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/ui-resource", ui_resource),
            Route("/api/cases", api_cases),
            Route("/api/flags", api_flags),
            Route("/api/review/{case_id}", api_review),
            Route("/api/tools/call", api_tool_call, methods=["POST"]),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run local MCP Apps host for case-review")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8012)
    args = parser.parse_args()
    uvicorn.run(create_host_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

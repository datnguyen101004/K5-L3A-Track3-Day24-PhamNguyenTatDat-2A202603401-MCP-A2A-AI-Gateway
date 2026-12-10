# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Cài đặt phụ thuộc bổ sung:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
```

## 1. MCP Apps: `case-review` (`advanced/mcp_apps/`)

- `server.py`: MCP server `case-review` dùng `mcp.server.apps.Apps` (`io.modelcontextprotocol/ui`), chỉ đọc `outputs/` và `traces/trace.jsonl`:
  - `review_case(case_id)`: gắn `ui://case-review/review.html` (`text/html;profile=mcp-app`), trả `structuredContent` gồm `assessment`, `financial_resolution`, `responsible_parties`, `data_conflicts`, timeline trace và liên kết `evidence_refs` với `tool_result_consumed` (phát hiện ref `"không liên kết"`).
  - `flag_case(case_id, reason_code)`: gắn `_meta.ui.visibility = ["app"]`, ghi idempotent vào `review/flags.jsonl` (không sửa `outputs/`).
  - `list_cases()`, `list_flagged()`: cho model liệt kê case và danh sách đã gắn cờ.
  - Kiểm tra `CASE_ID_PATTERN` (chặn `../secrets`) và `^[A-Z][A-Z0-9_]{2,79}$` cho `reason_code`.
- `review.html`: Giao diện HTML tự chứa (không CDN), xác thực `event.source === window.parent`, render bằng `textContent` (không `innerHTML`), giao tiếp JSON-RPC qua `postMessage`.
- `host_demo.py`: Host web local có iframe sandbox (`<iframe sandbox="allow-scripts">`) kết nối `case-review` qua `mcp.Client`.

Chạy demo & test:

```powershell
# Chạy test in-process bằng mcp.Client
.\.venv\Scripts\pytest.exe -q advanced\mcp_apps\test_mcp_apps.py

# Chạy MCP Apps host demo trên trình duyệt
.\.venv\Scripts\python.exe -m advanced.mcp_apps.host_demo --port 8012
# Mở http://127.0.0.1:8012/
```

## 2. AG-UI: Timeline điều tra & Chat (`advanced/ag_ui/`)

- `app.py`: Backend Starlette + `ag-ui-protocol` (`ag_ui.core`, `ag_ui.encoder`), giữ nguyên `src/student_agent/workflow.py`:
  - `ObservingGateway`: bọc `ResilientGateway`, stream `TOOL_CALL_START` → `TOOL_CALL_ARGS` → `TOOL_CALL_END` → `TOOL_CALL_RESULT` (chỉ gồm `{evidence_ref, domain, found}`, không lộ toàn bộ dữ liệu khách hàng).
  - `ObservingTrace`: bọc `TraceWriter` ghi ra `traces/agui-trace.jsonl` (tách biệt khỏi `traces/trace.jsonl` bài nộp), phát `STEP_STARTED` / `STEP_FINISHED` (khớp `stepName`) và `STATE_DELTA` (`add /timeline/-`).
  - Endpoint `POST /api/agent` nhận `RunAgentInput`, stream SSE đúng thứ tự `RUN_STARTED` → `STATE_SNAPSHOT` → `TOOL_CALL_*` / `STEP_*` / `STATE_DELTA` → `TEXT_MESSAGE_*` → `RUN_FINISHED` (hoặc `RUN_ERROR` khi solver lỗi); hỗ trợ chat hỏi đáp tiếp trên cùng `threadId` chỉ từ output đã có.
- `index.html`: Giao diện hai khung (Timeline điều tra + Chat), tự parse SSE từ `fetch` (`ReadableStream`) và áp dụng JSON Patch không dùng thư viện ngoài.

Chạy demo & test:

```powershell
# Chạy test AG-UI
.\.venv\Scripts\pytest.exe -q advanced\ag_ui\test_ag_ui.py

# Chạy demo trực tiếp với mock-server (ví dụ fault-rate 0.05)
.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05
# Terminal khác:
.\.venv\Scripts\python.exe -m advanced.ag_ui.app --port 8013
# Mở http://127.0.0.1:8013/
```

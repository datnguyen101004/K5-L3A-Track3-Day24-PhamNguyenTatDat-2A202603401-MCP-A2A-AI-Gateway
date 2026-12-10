# Architecture Record · Day 24 · Track 3

## 1. System overview

Hệ thống điều tra khiếu nại khách hàng theo mô hình **Coordinator – Specialist – Verifier** qua **MCP Evidence Gateway** và lớp bảo vệ **ResilientGateway**:

```text
inputs/<case_id>.json
   │
   ▼
day24 run (CLI) ──[case_received]──▶ trace.jsonl
   │
   ▼
Coordinator (workflow.solve_case)
   │  (phân tích sơ bộ customer_message, không gọi MCP)
   ├─▶ order-agent    ──(get_order, get_order_items)────────┐
   ├─▶ refund-agent   ──(get_refunds)───────────────────────┤
   ├─▶ payment-agent  ──(get_payments)──────────────────────┼─▶ ResilientGateway ─▶ MCP server
   ├─▶ shipment-agent ──(get_shipment)──────────────────────┤      (idempotency, retry=3, timeout=60s)
   └─▶ policy-agent   ──(get_policy: 5 topics)──────────────┘
   │
   ▼ (tổng hợp draft output + consumed evidence_refs)
Verifier (_verify_and_finalize, không gọi MCP)
   │  (kiểm invariant; hạ cấp nếu vi phạm; emit verification_completed)
   ▼
outputs/<case_id>.json + traces/trace.jsonl (case_finalized)
```

Mọi dữ liệu thực tế đều đi qua `ResilientGateway.call(...)` tới MCP server; không agent nào đọc trực tiếp file dữ liệu của server hay tự tạo `evidence_ref`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm & quyền gọi tool | Output / handoff |
| --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `customer_message`, `referenced_order_ids`, `received_at`) | Không gọi MCP tool. Phân loại intent từ `customer_message` bằng luật từ khoá (`_classify_intent`), điều phối specialist theo `order_status` và intent, ghép kết quả thành bản nháp output. | `task_assigned` cho specialist; chuyển bản nháp cho `verifier`. |
| `order-agent` | `case_id`, `order_id` | Chỉ được gọi `get_order` và `get_order_items`. Kiểm tra sự tồn tại và trạng thái đơn (`canceled`, `unavailable`, `delivered`), tổng `price + freight_value`, `shipping_limit_date`, `seller_id`. | `ORDER_NOT_FOUND`, `ORDER_<STATUS>`, `ITEMS_LOADED`, `ITEMS_EMPTY`. |
| `payment-agent` | `case_id`, `order_id` | Chỉ được gọi `get_payments`. Kiểm tra các giao dịch `captured`, phát hiện trùng `(authorization_id, payment_value)` (`_find_duplicate_captures`), thu thừa so với tổng tiền hàng + ship, hoặc tách nhiều lần thanh toán hợp lệ. | `PAYMENTS_LOADED`, `NO_PAYMENTS`. |
| `shipment-agent` | `case_id`, `order_id` | Chỉ được gọi `get_shipment`. Đối chiếu `delivered_at` và `estimated_delivery_date` (theo ngày lịch), kiểm tra xung đột với `order`, lấy `handed_to_carrier_at` và `carrier_id`. | `SHIPMENT_FOUND`, `SHIPMENT_NOT_FOUND`. |
| `refund-agent` | `case_id`, `order_id` | Chỉ được gọi `get_refunds`. Kiểm tra trạng thái hoàn tiền (`pending`, `failed`), `expected_by` so với `received_at`, và `amount` cần hoàn lại. | `REFUNDS_FOUND`, `NO_REFUNDS`. |
| `policy-agent` | `case_id`, `topic` | Chỉ được gọi `get_policy(topic)` (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`). Cung cấp quy tắc nghiệp vụ và quy tắc giải quyết xung đột nguồn. | `policy_decided` (kèm `evidence_ref`), `POLICY_<TOPIC>_APPLIED`. |
| `verifier` | Bản nháp output, `consumed_refs`, `valid_entities` | Không gọi MCP tool. Kiểm tra các bất biến về tổng tiền, `case_status`, quyền sở hữu `evidence_ref`, thực thể hợp lệ, cận `confidence`. | `verification_completed` (`PASS` hoặc `DOWNGRADED_<REASON>`). |

Các tool `get_seller`, `get_customer`, `get_product` được giữ ngoài phạm vi cấp phát mặc định để tránh gọi thừa và giữ độ chính xác evidence cao; thông tin `seller_id` và `customer_id` được trích xuất trực tiếp từ `get_order_items` và `get_order`.

## 3. Giao tiếp giữa các agent

- **Message envelope & correlation**: Mỗi hàm specialist nhận trực tiếp `(case_id, order_id/topic, gateway, helper)` và trả về tuple `(data_payload, evidence_ref)`. Toàn bộ thông điệp giao việc và bàn giao đều gắn chặt `case_id` qua `_TraceHelper`.
- **Trình tự điều phối và tránh vòng lặp**: Luồng thực thi là đồ thị có hướng không chu trình (DAG) từ `coordinator` → `order-agent` → specialist theo nhánh (`non_delivered`, `payment`, `delivery`) → `policy-agent` → `verifier`. Không có lời gọi đệ quy hay vòng lặp giữa các specialist nên không thể xảy ra deadlock hoặc lặp vô hạn.
- **Điều kiện handoff**:
  - `order-agent` trả `ORDER_NOT_FOUND` (`found=false`) → dừng nhánh specialist, chuyển thẳng sang kết luận `insufficient_evidence`.
  - `order-agent` trả `ORDER_CANCELED` → chuyển sang `refund-agent`; nếu `NO_REFUNDS` mới chuyển tiếp sang `payment-agent` và `policy-agent(refund)`.
  - `order-agent` trả `ORDER_UNAVAILABLE` → gọi `get_order_items` (`ITEMS_EMPTY` hoặc `ITEMS_LOADED`), `payment-agent`, `policy-agent(refund)`.
  - `order-agent` trả `ORDER_DELIVERED` → rẽ theo intent (`payment` hoặc `delivery`); nếu intent mơ hồ thì kiểm tra `payment-agent` trước rồi phân nhánh.
- **Bảo mật trace**: Chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name` và `evidence_refs` vào `traces/trace.jsonl`; không ghi nội dung `customer_message`, chain-of-thought hay thông tin cá nhân khách hàng.
- **Timeout**: Mỗi lời gọi MCP chịu ràng buộc `call_timeout = 60.0s` ở `ResilientGateway` (`RetryPolicy`).

## 4. Evidence lifecycle

1. **Xác thực MCP response**: `mcp_gateway.py` kiểm tra mọi phản hồi từ server theo schema `contracts/schemas/mcp-evidence-response-v1.schema.json`. Response sai contract bị phân loại `INVALID_RESPONSE` (`ValueError`) và không được dùng.
2. **Ghi nhận tiêu thụ (`tool_result_consumed`)**: Ngay khi một specialist nhận được evidence từ `gateway.call(...)`, `_TraceHelper.consume(...)` đăng ký `evidence_ref` vào tập `consumed_refs` của case hiện tại và emit sự kiện `tool_result_consumed` với đúng `actor`, `tool_name` và `[evidence_ref]`.
3. **Ánh xạ vào kết luận**: Chỉ các `evidence_ref` thực sự đóng góp vào quyết định nghiệp vụ mới được đưa vào `output["evidence_refs"]` và `claim_assessments[].evidence_refs`, đồng thời trích xuất đúng entity từ payload tương ứng vào `valid_entities`.
4. **Cô lập giữa các case**: `idempotency_key(case_id, tool, args)` luôn băm kèm `case_id`, và `cli.py` gọi `gateway.forget_case(case_id)` trong khối `finally` sau mỗi case để xoá sạch cache trong bộ nhớ, đảm bảo evidence không bao giờ bị dùng chéo case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (`503 service unavailable, try again`) | Có: tối đa 3 lần (`max_attempts=3`), exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter (`0.25`), `call_timeout=60s` (`resilience.py`) | Hết retry thì `GatewayError(transient)`, CLI bắt ngoại lệ và tạo `insufficient_evidence` (`fallback.py`, `confidence=0.2`, hoàn `0 BRL`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (tool error hoặc `data.found=false`) | Không: lỗi `not_found` cache âm theo idempotency key; còn `data.found=false` là evidence hợp lệ của sự vắng mặt | Agent nhận `found=false` kết luận `insufficient_evidence` và trích dẫn chính `evidence_ref` đó; nếu tool error `not_found` thì CLI fallback | `handoff` (`ORDER_NOT_FOUND`), `verification_completed` (`PASS` hoặc `FALLBACK_TOOL_NOT_FOUND`) |
| Response sai evidence contract | Không (`ErrorKind.INVALID_RESPONSE`) | Fallback ở CLI, không dùng dữ liệu sai contract | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống dùng chế độ rules-only (`LLM_PROVIDER` trống) với bộ từ khoá tất định trong `_classify_intent` | Không trace prompt; rules-only không phát sinh LLM call |
| Source conflict (`order` vs `shipment` lệch `delivered_at`) | Không (dữ liệu hợp lệ nhưng mâu thuẫn) | `policy-agent` gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn (`selected_source="shipment"`), ghi nhận vào `data_conflicts` và giữ `confidence=0.92` | `task_assigned` (`FETCH_POLICY_DATA_SOURCES`), `policy_decided` (`RESOLVE_DELIVERY_DATE_CONFLICT`) |
| Invalid specialist result (vi phạm invariant ở `verifier`) | Không | `verifier` (`_verify_and_finalize`) không tự sửa số liệu cho đẹp mà hạ cấp case về `insufficient_evidence` / `needs_investigation`, `confidence=0.2`, `recommended_refund_brl=0.0`, giữ lại các `evidence_ref` đã tiêu thụ hợp lệ | `verification_completed` (`DOWNGRADED_<REASON>`) |

## 6. Verification invariants

Trước khi trả kết quả ra khỏi `solve_case`, `verifier` (`_verify_and_finalize`) kiểm tra 7 nhóm bất biến:

1. **Tổng tiền hoàn (`money totals`)**: `round(sum(line["amount_brl"] for line in refund_lines), 2) == round(recommended_refund_brl, 2)`.
2. **Nhất quán trạng thái & hành động (`responsibility/action consistency`)**: Nếu `case_status == "no_action"` thì `recommended_refund_brl == 0` và `refund_lines == []`; nếu `case_status == "action_required"` thì `resolution_actions` không được rỗng.
3. **Cận tin cậy (`confidence bounds`)**: `0.0 <= confidence <= 1.0`.
4. **Sở hữu & liên kết chứng cứ (`evidence ownership & claim linkage`)**: Danh sách `evidence_refs` không rỗng (trừ trường hợp thiếu `referenced_order_ids`) và mọi ref đều phải thuộc tập `consumed_refs` đã ghi `tool_result_consumed` trong chính `case_id` này.
5. **Phạm vi thực thể (`entity scope`)**: Mọi ID trong `order_ids`, `item_ids`, `seller_ids`, `payment_references`, `shipment_ids` đều phải nằm trong `valid_entities` thu được từ payload MCP của case đó (ví dụ `unavailable_order_paid` khi `items == []` thì `seller_ids == []`).
6. **Bất biến `insufficient_evidence`**: Nếu `primary_issue == "insufficient_evidence"` thì `recommended_refund_brl == 0` và `confidence <= 0.4`.
7. **Schema compliance**: Output tuân thủ cấu trúc `day24-l3a-output-v2` và được CLI xác thực lại bằng `contracts.validate_output(...)` theo `contracts/schemas/l3a-output-v2.schema.json`.

## 7. Reproducibility

- **Môi trường & Runtime**: Python `3.12.2` trên Windows, chạy trong `.venv` độc lập cài bằng `pip install -e ".[dev]"` từ `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`, `ruff>=0.12,<1`).
- **Chế độ suy luận**: Rules-only (`LLM_PROVIDER=` để trống trong `.env`), hoàn toàn tất định (không phụ thuộc seed ngẫu nhiên của LLM).
- **Lệnh thực thi đồng thời & cấu hình retry**: `cli.py` chạy tuần tự 100 case (`L3A_MOCK_001`..`L3A_MOCK_100`) qua một phiên `ResilientGateway` với `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)`.
- **Lệnh tái lập kết quả chuẩn**:
  - Terminal 1: `.\.venv\Scripts\day24.exe mock-server` (mặc định `--host 127.0.0.1 --port 8001 --fault-rate 0.0`).
  - Terminal 2: `.\.venv\Scripts\day24.exe run --note "final"`, sau đó `.\.venv\Scripts\day24.exe validate`, `.\.venv\Scripts\day24.exe package`, và `.\.venv\Scripts\day24.exe verify --mssv 2A202603401`.
- **Bảo mật**: Khoá `MCP_API_KEY` lưu cục bộ trong `.env` (được `.gitignore` loại trừ) và không xuất hiện trong mã nguồn hay tài liệu này.

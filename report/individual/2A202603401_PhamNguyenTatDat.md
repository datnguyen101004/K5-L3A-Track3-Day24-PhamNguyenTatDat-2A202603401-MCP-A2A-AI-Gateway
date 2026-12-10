# Báo cáo Day 24 · Track 3 · Phạm Nguyễn Tất Đạt · 2A202603401

Fork: https://github.com/datnguyen101004/K5-L3A-Track3-Day24-PhamNguyenTatDat-2A202603401-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3c96ba9`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Với `--fault-rate 0`, server không tiêm lỗi `503 service unavailable`, toàn bộ 352 logical requests đều thành công ngay ở lần gọi đầu tiên (`attempt=1`), nên không phát sinh retry hay fallback. |
| `fault=0.05` | 18 (khoảng 15–25) | 0 (tối đa 1) | Với `requests = 352` và `RetryPolicy(max_attempts=3)`, kỳ vọng số lần retry xấp xỉ `352 * (0.05 + 0.05^2) = 18.48`. Xác suất một request lỗi cả 3 lần liên tiếp là `0.05^3 = 0.000125`, kỳ vọng số request rơi vào fallback chỉ khoảng `352 * 0.000125 ≈ 0.044`, nên retry che gần như hoàn toàn lỗi. |
| `fault=0.2` | 85 (khoảng 75–95) | 3 (khoảng 1–5) | Với `requests = 352` và `F = 0.2`, kỳ vọng số retry xấp xỉ `352 * (0.2 + 0.2^2) = 84.48`. Xác suất một request lỗi cả 3 lần liên tiếp tăng lên `0.2^3 = 0.008`, tương ứng kỳ vọng `352 * 0.008 ≈ 2.82` request chạm trần `max_attempts=3` và gây `GatewayError(transient)` (dự kiến 2–4 case fallback; các case fallback sẽ dừng sớm các lời gọi phía sau nên `requests` thực tế có thể giảm nhẹ vài request). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Cả 3 mức dự đoán đều nằm đúng trong khoảng kỳ vọng (`fault=0`: dự đoán `0` retry / `0` fallback, thực tế `0` / `0`; `fault=0.05`: dự đoán `18 (15–25)` retry / `0` fallback, thực tế `22` / `0`; `fault=0.2`: dự đoán `85 (75–95)` retry / `3 (1–5)` fallback, thực tế `86` / `3`). Chênh lệch nhỏ (`22` so với `18.48` ở `fault=0.05` và `86` so với `84.48` ở `fault=0.2`, đồng thời `requests` giảm từ `352` xuống `346` ở `fault=0.2`) là do biến động ngẫu nhiên (Bernoulli trials) của bộ sinh số giả ngẫu nhiên trong `EvidenceService` và việc 3 case fallback (`L3A_MOCK_002`, `L3A_MOCK_057`, `L3A_MOCK_058`) dừng sớm ngay khi `gateway.call(...)` văng `GatewayError`, làm bỏ qua các lời gọi tool tiếp theo của 3 case đó.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `8ad0bbd0866a` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `8ad0bbd0866a` | 352 | 374 | 22 | 0 | 0 |
| `fault=0.2` | `8ad0bbd0866a` | 346 | 432 | 86 | 3 | 3 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Trên tập 100 case với `RetryPolicy(max_attempts=3)`, cơ chế retry che phủ hoàn toàn lỗi tạm thời ở điều kiện `fault=0.05` (`retries=22`, `failures=0`, `fallback_cases=0` trên `352` requests), không khác biệt về tỷ lệ thành công so với `fault=0` (`retries=0`, `failures=0`, `fallback_cases=0`). Khi tăng lên điều kiện `fault=0.2`, xác suất một logical request gặp `503 service unavailable, try again` ở cả 3 lần thử tăng lên $0.2^3 = 0.008$, khiến retry không còn che hết lỗi và phát sinh `failures=3` cùng `fallback_cases=3` (trên `346` requests, `retries=86`).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Vì trong `workflow.py`, mỗi cặp `(case_id, tool, args)` chỉ được gọi 1 lần (`cache_hits=0`, `inflight_joins=0`), nhưng mỗi lần thử lại trong `_call_with_retry` (`resilience.py`) đều tăng `server_calls` lên 1 trước khi gọi MCP server, nên luôn thoả đẳng thức `server_calls = requests + retries`. Cụ thể: ở `fault=0`, `server_calls - requests = 352 - 352 = 0`; ở `fault=0.05`, `server_calls - requests = 374 - 352 = 22` (bằng đúng `retries=22`, tăng +6,25% số cuộc gọi tới server); ở `fault=0.2`, `server_calls - requests = 432 - 346 = 86` (bằng đúng `retries=86`, tăng +24,86% số cuộc gọi tới server).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Có 3 case rơi vào fallback ở điều kiện `fault=0.2`: `L3A_MOCK_002` (lỗi ở `get_shipment` sau 3 lần thử), `L3A_MOCK_057` (lỗi ở `get_shipment` sau 3 lần thử), và `L3A_MOCK_058` (lỗi ở `get_order_items` sau 3 lần thử). Cả 3 case đều bị `cli.py` hạ kết luận về `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0` và chỉ có `FALLBACK_TOOL_TRANSIENT` trong trace. So với lần chạy sạch `fault=0` (`final`), kết luận thực tế của 3 case này bị mất hoàn toàn: `L3A_MOCK_002` và `L3A_MOCK_057` thực chất là `late_delivery_logistics` (có hoàn phí vận chuyển), còn `L3A_MOCK_058` là `unavailable_order_paid` (hoàn toàn bộ tiền đã thu), nên ở `fault=0.2` các case này sẽ mất điểm nghiệp vụ và thiếu evidence bắt buộc.

## 2. Naive so với resilient (`day24 simulate`)

Kết quả chạy lệnh `day24 simulate`:

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Kịch bản crash (`server_503_twice`)**: Ở bản `naive`, ngay ở lời gọi `get_order` đầu tiên gặp lỗi `503 service unavailable`, hệ thống không bắt và không phân loại lỗi tạm thời nên `CRASH` toàn bộ lượt chạy ngay tại `calls=1`. Ở bản `resilient`, hàm `classify(exc)` trong `resilience.py` khớp chuỗi `"503"` và `"unavailable"` trong `TRANSIENT_MARKERS` để gán `ErrorKind.TRANSIENT`, sau đó vòng lặp `_call_with_retry` thử lại với exponential backoff + jitter tối đa `max_attempts=3` lần; nhờ vậy sau `2` lần retry (`calls=4`), `get_order` và `get_payments` thành công (`OK`).
- **Kịch bản gọi trùng (`duplicate_calls`)**: Khi nhiều agent cùng gọi `get_order` (3 lần song song + 1 lần tuần tự), bản `naive` đẩy đủ cả `5` lời gọi tới server (`calls=5`). Trong `resilience.py`, `ResilientGateway.call` tính khoá chuẩn hoá `idempotency_key(case_id, tool_name, arguments)` bằng SHA-256: các lời gọi song song cùng khoá dùng chung một `asyncio.Future` trong `self._inflight` (`inflight_joins`), còn lời gọi sau đọc lại kết quả từ `self._results` (`cache_hits`), nên tổng cộng chỉ có `2` lần gọi thật tới server và loại bỏ `dedup=3` lần gọi trùng.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

- **`case_id`**: `L3A_MOCK_007`
- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Quá trình điều tra & tool**: `coordinator` giao `LOOKUP_ORDER` cho `order-agent`. `order-agent` gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")`, nhận kết quả `data = {"order_id": "17730abfa8d9d28e57620c6e99043790", "found": false}` kèm cảnh báo `entity not found in source system` và mã `ev_MOCK_6LisdZFlA8Zyl5Y8bEYwwubRAaFAmwKS`. `order-agent` ghi `tool_result_consumed`, handoff `ORDER_NOT_FOUND` và dừng gọi các tool miền khác để tránh lãng phí và giữ độ chính xác evidence. `verifier` kiểm tra invariants và ghi `verification_completed (PASS)`.
- **Kết luận & confidence**: `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0.0`, `affected_entities` để rỗng vì không có thực thể xác thực trong hệ thống nguồn, chỉ trích dẫn `ev_MOCK_6LisdZFlA8Zyl5Y8bEYwwubRAaFAmwKS` làm bằng chứng của sự vắng mặt.

### 3.2 Một case có `data_conflicts`

- **`case_id`**: `L3A_MOCK_021`
- **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Quá trình điều tra & tool**:
  1. `order-agent` gọi `get_order` (`ev_MOCK_0p9VCnFnVsM4W9DyrdLSI7MclL_AGjQA`) → `order_status = "delivered"`, `order_delivered_customer_date = "2018-01-08 17:35:24"`, `order_estimated_delivery_date = "2017-12-18 00:00:00"`.
  2. `shipment-agent` gọi `get_shipment` (`ev_MOCK_Y7e3BRz9MPW0HUlt__eSgUwPN-z0yBi2`) → `shipment_id = "shp_e7b02ba14ca27a5b"`, `carrier_id = "carrier_loggi"`, `handed_to_carrier_at = "2017-11-29 18:59:01"`, `delivered_at = "2018-01-09 19:35:24"`.
  3. Phát hiện xung đột ngày giao (`order` ghi `2018-01-08`, `shipment` ghi `2018-01-09`), `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_2uFdBqTHXPeZ7Uwls1YyAyxm88qe5GRg`) và áp dụng quy tắc `Carrier tracking (shipment) is authoritative over the order record`, ghi vào `data_conflicts` với `selected_source = "shipment"`.
  4. `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_dfFy5G46niJMjPgYQUQIRZ3BRShbpLCX`); `order-agent` gọi `get_order_items` (`ev_MOCK_ZklVJcv7nbOtkfjR7ihLHpvJzbhyEq-e`) lấy `freight_value = 14.1` BRL và `shipping_limit_date = "2017-12-04 03:31:44"`. Vì `handed_to_carrier_at` (`2017-11-29 18:59:01`) sớm hơn `shipping_limit_date` (`2017-12-04 03:31:44`) nên lỗi thuộc hãng vận chuyển.
- **Kết luận & confidence**: `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `confidence = 0.92` (hạ nhẹ từ `0.95` do có xung đột nguồn), `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, hoàn `14.1` BRL phí vận chuyển, trích dẫn đủ 5 `evidence_ref` nêu trên.

### 3.3 Một case bạn làm sai hoặc không chắc

- **`case_id`**: `L3A_MOCK_082`
- **Lời khách**: `"Where is the refund for canceled order ec07c952b2e699cd885db38a3c9362f9?"`
- **Quá trình điều tra & kết quả hiện tại**: `order-agent` gọi `get_order` (`ev_MOCK_Dos9r5Bj_Qxs-YSku3KSBx-sv-4VIviQ`, `order_status = "canceled"`), `refund-agent` gọi `get_refunds` (`ev_MOCK_6muxsPqDPdNp6qFVoj2-Wz_gtY71ubOn`, có 1 bản ghi `rf_f18a5320bea10016` trạng thái `failed`, `failure_reason = "issuer_declined"`, `amount = 109.71`, `payment_reference = "pay_faa0604f1fcbbb7e"`), `policy-agent` gọi `get_policy(topic="refund_sla")` (`ev_MOCK_dhD9p9oHg9tY1RSE88hC0w4TE76d3CR1`). Hệ thống kết luận `primary_issue = "refund_failed"`, `case_status = "action_required"`, `confidence = 0.95`, hoàn `109.71` BRL cho `entity_id = "rf_f18a5320bea10016"`.
- **Điểm không chắc & cách sửa**: Khi đối chiếu thêm với dữ liệu MCP từ `get_payments` ở bước khảo sát, đơn `ec07c952b2e699cd885db38a3c9362f9` thực chất có **2** giao dịch thanh toán tách phần (`pay_faa0604f1fcbbb7e` = `7.32` BRL bằng `credit_card` và `pay_a8fa907383245b2e` = `102.39` BRL bằng `voucher`, tổng `109.71` BRL), nhưng bản ghi `refund` chỉ gắn `payment_reference = "pay_faa0604f1fcbbb7e"`. Vì nhánh `refund_failed` hiện tại không gọi `get_payments` (để giữ gọn theo bảng gợi ý của `docs/GUIDE.md`), `affected_entities.payment_references` chỉ liệt kê `["pay_faa0604f1fcbbb7e"]` thay vì cả 2 `payment_reference`. Nếu cần độ bao phủ thực thể tuyệt đối, có thể cho `payment-agent` gọi thêm `get_payments` đối với mọi đơn có `refund_failed` để xác minh tổng tiền `captured` khớp `refund.amount` và thu thập đủ danh sách `payment_references`, chấp nhận tăng thêm 1 MCP call cho mỗi case `refund_failed`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các kịch bản như trừ tiền trùng, thu thừa, hoàn tiền lỗi hay xung đột nguồn là dữ liệu tổng hợp theo quy tắc cố định, chưa phản ánh các ngoại lệ phức tạp ngoài thực tế (ví dụ hoàn tiền một phần nhiều đợt, chargeback ngân hàng, huỷ từng item trong đơn nhiều seller). |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại bằng từ khoá (`_classify_intent`) đạt độ chính xác cao trên 18 mẫu câu tiếng Anh chuẩn hoá của bộ case, nhưng sẽ dễ định tuyến nhầm hoặc bỏ sót intent nếu gặp tin nhắn khách hàng viết tự do, đa ngôn ngữ, viết tắt hoặc chứa nhiều khiếu nại cùng lúc. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi `503` được tiêm độc lập theo xác suất đều với độ trễ gần bằng 0 ở local, chưa mô phỏng được sự cố dây chuyền ngoài thực tế (outage kéo dài hàng phút, nghẽn băng thông, mất kết nối bán phần hoặc lỗi timeout không đồng nhất giữa các microservice). |
| Chấm bằng scorer so với đáp án có sẵn | Điểm tự động phản ánh mức độ khớp với bộ quy tắc và ràng buộc của benchmark nội bộ trên tập 100 case này, không thể suy thẳng ra chất lượng xử lý của nhân viên chăm sóc khách hàng hay mức độ hài lòng của khách hàng thật. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Công cụ AI**: Sử dụng trợ lý lập trình AI (Antigravity / Gemini) để hỗ trợ cài đặt môi trường, khảo sát dữ liệu qua MCP, viết và chuẩn hoá code `src/student_agent/workflow.py`, chạy các thí nghiệm độ bền và tổng hợp số liệu vào `ARCHITECTURE.md` cùng báo cáo này; toàn bộ logic và số liệu đã được kiểm tra lại trực tiếp qua `day24 validate`, `day24 verify` và `pytest`.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `CHECKPOINTS.md`, `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, cùng các schema trong `contracts/schemas/`.
- **Trao đổi cá nhân**: Làm việc độc lập, không trao đổi hoặc sao chép code/báo cáo với học viên khác.

## 6. Bonus (nếu làm)

Đã triển khai cả hai phần bài tập nâng cao trong thư mục `advanced/` (chi tiết lệnh chạy ở [advanced/README.md](../../advanced/README.md)):

### 6.1 Bonus 1 · MCP Apps (`advanced/mcp_apps/`)

- **Thành phần**: `server.py` (MCP server `case-review` dùng `mcp.server.apps.Apps`), `review.html` (HTML tự chứa, kiểm tra `event.source === window.parent`, chỉ dùng `textContent`), `host_demo.py` (host iframe sandbox cổng `8012`), và `test_mcp_apps.py` (`3 passed` với `mcp.Client` in-process).
- **Lệnh chạy**: `.\.venv\Scripts\pytest.exe -q advanced\mcp_apps\test_mcp_apps.py` và `.\.venv\Scripts\python.exe -m advanced.mcp_apps.host_demo --port 8012`.
- **Demo trực tiếp & ảnh chụp màn hình**: Đã mở `http://127.0.0.1:8012/` trên trình duyệt, duyệt tuần tự 3 case (`L3A_MOCK_001`, `L3A_MOCK_007`, `L3A_MOCK_021`) và gửi `flag_case` trên `L3A_MOCK_021` với mã `MANUAL_REVIEW_NEEDED`:

![MCP Apps Case Review UI](assets/mcp_apps_ui.png)

![MCP Apps Flag Case](assets/mcp_apps_flag.png)

- **Trả lời câu hỏi thảo luận**:
  1. *Vì sao tách server duyệt khỏi Evidence Gateway?* Để tuân thủ nguyên tắc phân tách quyền (least privilege): `case-review` chỉ đọc `outputs/` và `traces/trace.jsonl`, không thể truy vấn hay tạo mới `evidence_ref` ở Evidence Gateway, tránh làm sai lệch audit log hoặc trộn vai trò thu thập dữ liệu với vai trò hậu kiểm.
  2. *Khi nào nên để con người duyệt trước khi hoàn tiền?* Khi `confidence` thấp (ví dụ `< 0.7` hoặc `insufficient_evidence`), khi có `data_conflicts` giữa các nguồn dữ liệu, hoặc khi số tiền hoàn `recommended_refund_brl` vượt ngưỡng rủi ro tài chính định trước.
  3. *Dữ liệu nào không được phép đi qua kênh `postMessage`?* Khoá API (`MCP_API_KEY`, `.env`), prompt nội bộ / chain-of-thought của model, thông tin định danh nhạy cảm (PII) không cần thiết cho việc kiểm duyệt, và bất kỳ HTML thô chưa kiểm soát nào để tránh XSS qua iframe.

### 6.2 Bonus 2 · AG-UI (`advanced/ag_ui/`)

- **Thành phần**: `app.py` (Starlette + `ag-ui-protocol` với `ObservingGateway` và `ObservingTrace` ghi trace riêng vào `traces/agui-trace.jsonl`, giữ nguyên `src/student_agent/workflow.py`), `index.html` (hai khung Timeline điều tra + Chat, tự parse SSE qua `ReadableStream` và áp dụng JSON Patch), và `test_ag_ui.py` (`2 passed` kiểm tra thứ tự event, khôi phục `STATE_SNAPSHOT + STATE_DELTA`, chat tiếp trong cùng `threadId`, và `RUN_ERROR` khi solver lỗi).
- **Lệnh chạy**: chạy `.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05`, rồi `.\.venv\Scripts\python.exe -m advanced.ag_ui.app --port 8013` và `.\.venv\Scripts\pytest.exe -q advanced\ag_ui\test_ag_ui.py`.
- **Demo trực tiếp & ảnh chụp màn hình**: Đã mở `http://127.0.0.1:8012/` trên trình duyệt, duyệt tuần tự 3 case (`L3A_MOCK_001`, `L3A_MOCK_007`, `L3A_MOCK_021`) và gửi `flag_case` trên `L3A_MOCK_021` với mã `MANUAL_REVIEW_NEEDED`:

![MCP Apps Case Review UI](assets/mcp_apps_ui.png)

![MCP Apps Flag Case](assets/mcp_apps_flag.png)

- **Demo trực tiếp & ảnh chụp màn hình**: Đã chạy `day24 mock-server --fault-rate 0.05` cùng `advanced.ag_ui.app`, điều tra `L3A_MOCK_021` qua SSE + JSON Patch và hỏi đáp tiếp trong cùng `threadId`:

![AG-UI Timeline and Chat Demo](assets/ag_ui_demo.png)

- **Trả lời câu hỏi thảo luận**:
  1. *Vì sao `TOOL_CALL_RESULT` chỉ nên mang tóm tắt (`evidence_ref`, `domain`, `found`) thay vì toàn bộ dữ liệu?* Để giảm băng thông stream SSE và ngăn rò rỉ dữ liệu chi tiết/PII của khách hàng ra giao diện frontend khi người dùng chỉ cần quan sát tiến trình điều tra.
  2. *`STATE_SNAPSHOT` so với `STATE_DELTA`: khi nào nên gửi lại snapshot?* Gửi `STATE_SNAPSHOT` lúc bắt đầu run (`RUN_STARTED`) hoặc khi client kết nối lại / bỏ lỡ sequence và state bị lệch; còn trong quá trình chạy bình thường chỉ gửi `STATE_DELTA` (`add /timeline/-`, `replace /output`) để cập nhật tăng dần gọn nhẹ.
  3. *Nếu người dùng đóng tab giữa chừng, backend nên làm gì với lần điều tra đang chạy?* Bắt `asyncio.CancelledError` trong generator SSE và gọi `task.cancel()` trên task đang chạy `solve_case`, đồng thời đảm bảo `forget_case(case_id)` vẫn dọn cache của `ResilientGateway` để giải phóng tài nguyên ngay lập tức.

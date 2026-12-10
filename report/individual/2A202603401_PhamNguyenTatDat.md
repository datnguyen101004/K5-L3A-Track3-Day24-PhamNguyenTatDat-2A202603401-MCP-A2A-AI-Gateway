# Báo cáo Day 24 · Track 3 · Phạm Nguyễn Tất Đạt · 2A202603401

Fork: https://github.com/datnguyen101004/K5-L3A-Track3-Day24-PhamNguyenTatDat-2A202603401-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Với `--fault-rate 0`, server không tiêm lỗi `503 service unavailable`, toàn bộ 352 logical requests đều thành công ngay ở lần gọi đầu tiên (`attempt=1`), nên không phát sinh retry hay fallback. |
| `fault=0.05` | 18 (khoảng 15–25) | 0 (tối đa 1) | Với `requests = 352` và `RetryPolicy(max_attempts=3)`, kỳ vọng số lần retry xấp xỉ `352 * (0.05 + 0.05^2) = 18.48`. Xác suất một request lỗi cả 3 lần liên tiếp là `0.05^3 = 0.000125`, kỳ vọng số request rơi vào fallback chỉ khoảng `352 * 0.000125 ≈ 0.044`, nên retry che gần như hoàn toàn lỗi. |
| `fault=0.2` | 85 (khoảng 75–95) | 3 (khoảng 1–5) | Với `requests = 352` và `F = 0.2`, kỳ vọng số retry xấp xỉ `352 * (0.2 + 0.2^2) = 84.48`. Xác suất một request lỗi cả 3 lần liên tiếp tăng lên `0.2^3 = 0.008`, tương ứng kỳ vọng `352 * 0.008 ≈ 2.82` request chạm trần `max_attempts=3` và gây `GatewayError(transient)` (dự kiến 2–4 case fallback; các case fallback sẽ dừng sớm các lời gọi phía sau nên `requests` thực tế có thể giảm nhẹ vài request). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>

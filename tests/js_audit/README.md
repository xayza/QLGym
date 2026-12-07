# Kiểm thử JS (chạy bằng node, không cần trình duyệt)

Các harness trích hàm thật từ `app/static/app.js` rồi chạy kịch bản kiểm tra:

- `test_b3_paid_amount_cap.js` — "Thu tiền ngay" vượt công nợ thì chỉ thu đúng phần còn nợ.
- `test_b4_vietqr_timer.js` — đóng khung Thu tiền thì dừng hỏi SePay; mở QR lại không chạy chồng timer.
- `test_b6_end_date_preview.js` — xem trước ngày hết hạn khớp cách tính của máy chủ (kẹp cuối tháng).

Chạy: `node tests/js_audit/test_b3_paid_amount_cap.js` (tương tự cho 2 file còn lại).

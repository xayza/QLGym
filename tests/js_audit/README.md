# Kiểm thử JS (chạy bằng node, không cần trình duyệt)

Các harness trích hàm thật từ `app/static/app.js` rồi chạy kịch bản kiểm tra:

- `test_b3_paid_amount_cap.js` — "Thu tiền ngay" vượt công nợ thì chỉ thu đúng phần còn nợ.
- `test_b4_vietqr_timer.js` — đóng khung Thu tiền thì dừng hỏi SePay; mở QR lại không chạy chồng timer.
- `test_b6_end_date_preview.js` — xem trước ngày hết hạn khớp cách tính của máy chủ (kẹp cuối tháng).
- `test_audit5_receipt.js` — biên nhận có mã hóa đơn và ngày thanh toán.
- `test_audit5_no_auto_profile.js` — thu tiền / check-in tay xong không tự mở hồ sơ hội viên.
- `test_audit5_search_debounce.js` — gõ tìm kiếm hội viên / lịch sử ra vào debounce, nhiều phím chỉ tải lại 1 lần.
- `test_audit6_camera_quality.js` — ngưỡng sáng/nét/chính giữa của camera chụp mặt (tối/chói/mờ/giữa trơn/mặt nét giữa nền sắc).
- `test_audit6_notifications.js` — cả 6 loại chuông đều mở đúng hồ sơ/trang.
- `test_audit7_logout.js` — bấm Đăng xuất phải gọi POST /api/logout để hủy phiên thật trên server.
- `test_audit7_global_search.js` — tìm kiếm toàn app gõ không ra ai thì báo rõ "Không tìm thấy", chưa gõ thì ẩn khung.
- `test_audit8_enterapp_logout.js` — mở app mà tải dữ liệu lỗi mạng thì chỉ báo lỗi, không được đăng xuất oan; chỉ lỗi "Chưa đăng nhập" mới đăng xuất.
- `test_audit9_bell_refresh.js` — chuông tự làm mới mỗi 60 giây, lỗi mạng giữ chuông cũ.
- `test_audit9_toast_queue.js` — quét mặt liên tiếp được xếp hàng đợi và hiện đủ từng cái.
- `test_audit9_version.js` — 3 form sửa gửi kèm expected_version.
- `test_audit9_vietqr_form.js` — form VietQR điền đúng cài đặt đã lưu khi tải lại trang.
- `test_audit10_toast_queue_cap.js` — hàng đợi thông báo quét mặt có giới hạn (tối đa 5 cái chờ mới nhất).
- `test_audit10_no_print_cancelled_receipt.js` — hóa đơn đã hủy không còn nút In biên nhận.

Chạy: `node tests/js_audit/test_b3_paid_amount_cap.js` (tương tự cho 2 file còn lại).
- `test_audit12_face_burst.js` — máy quét dồn 60 sự kiện mới cùng lúc: đánh dấu đã đọc hết tới id lớn nhất, chỉ hiện tối đa 5 mới nhất, các cái đã bỏ không hiện lại ở lần poll sau.
- `test_audit14_audit_actor.js` — nhật ký thao tác hệ thống hiện người làm là "Hệ thống" thay vì trống.
- `test_audit14_no_avatar_file.js` — không còn mã chết đọc file ảnh đại diện trong hàm lưu form.
- `test_audit20_toast_rejected_kept.js` — cắt hàng đợi toast còn 5 nhưng giữ thông báo rejected.
- `test_audit30_vietqr_partial.js` — QR nhận một phần giữ khung + hiện còn nợ, trả đủ mới đóng, hóa đơn hủy báo rõ.
- `test_audit31_js_races.js` — poll quét mặt/QR/camera/modal/tìm kiếm không race, form cài đặt đang gõ không bị ghi đè, tiền/ngày/tên biên, popup in bị chặn.

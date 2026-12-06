# Club Gym Bắc Cường

Club Gym Bắc Cường là phần mềm quản lý phòng gym chạy local trên máy, dữ liệu lưu bằng SQLite.

## Chạy bản Phase 1

Yêu cầu: Python 3.11+.

```powershell
python run.py
```

App tự mở trình duyệt tại `http://127.0.0.1:8765`. Tài khoản thử:

- Tên đăng nhập: `admin`
- Mật khẩu: `admin123`

Trên Windows có thể bấm đúp `run.bat` nếu máy đã cài Python.

## GitHub chạy trực tiếp được không?

GitHub dùng để lưu code và quản lý phiên bản. Bản QLGym hiện tại có backend local và SQLite nên không chạy trực tiếp trên GitHub Pages. Muốn chạy thử, pull code về máy rồi chạy `python run.py` trong VS Code hoặc bấm `run.bat`. Khi bản chạy ổn, dự án sẽ đóng gói thành `QLGym-Setup.exe` để cài như ứng dụng thông thường.

## Kết nối máy quét mặt

Máy quét mặt dạng HANET/Access nối qua LAN/WiFi, không cắm USB vào máy tính. Đặt máy quét và máy tính chạy QLGym cùng mạng nội bộ, đăng ký khuôn mặt trên máy quét với mã người dùng trùng mã hội viên trong QLGym hoặc điền mã đó vào ô **Mã trên máy quét mặt** của hội viên.

Cấu hình webhook/API của máy quét gửi sự kiện nhận diện về:

```text
POST http://<IP-may-tinh>:8765/api/face-events
Header: X-Device-Token: <token>  (chỉ bắt buộc khi đặt biến môi trường QLGYM_FACE_TOKEN; không đặt token thì app nhận sự kiện từ IP nội bộ trong LAN)
Body JSON chứa mã người dùng, ví dụ: {"external_member_id":"HV0001"}
```

Payload thực tế tùy model/API của máy; QLGym nhận các khóa mã người dùng phổ biến như `external_member_id`, `member_code`, `person_id`, `user_id`, `face_id`, `employee_id` ở cấp ngoài hoặc trong `data/person/user/employee`.

## Phase 1 gồm

- Đăng nhập cơ bản.
- Hội viên: thêm, sửa, xóa mềm, tìm kiếm, trạng thái.
- Gói tập: thêm, sửa, xóa mềm, giá, thời hạn, số buổi.
- Khuyến mại: set chương trình từ ngày đến ngày, giảm theo %/tiền cố định hoặc tặng thêm ngày tập cho người mới đăng ký.
- Đăng ký gói: đăng ký, gia hạn, đổi gói, áp dụng khuyến mại, lịch sử, cảnh báo sắp hết hạn.
- Thanh toán: hóa đơn, thu tiền mặt/chuyển khoản, công nợ, lịch sử.
- Điểm danh tự động: app nhận quét mặt ở mọi trang, quét xong tự check-in/check-out và hiện thông báo đúng hội viên/thông tin trên màn hình; vẫn có điểm danh thủ công dự phòng.
- Tổng quan: hội viên, doanh thu, check-in hôm nay, gói phổ biến.

## Kiểm thử

```powershell
python -m unittest discover -s tests
```

## Dữ liệu

Database mặc định nằm tại `data/qlgym.db`. Không commit file database lên GitHub.

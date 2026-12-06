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

## Kết nối máy quét mặt DAHAHI

Máy quét mặt của phòng là DAHAHI DAH-1017. Cắm máy vào LAN cùng mạng với máy tính chạy QLGym (WiFi là tùy chọn theo cấu hình máy). Cách nối chính: vào trang **Điểm danh** trong QLGym, nhập website DAHAHI, App key/API Secret Key và mã thiết bị lấy từ tài khoản DAHAHI, bật **Tự đồng bộ DAHAHI**. App sẽ lấy lượt quét từ DAHAHI, đối chiếu mã chấm công với mã hội viên hoặc ô **Mã trên máy quét mặt**, tự check-in/check-out và hiện thông báo hội viên vừa đến ở mọi trang.

Nếu nhà cung cấp DAHAHI cấp API URL riêng, nhập vào ô **API URL**. Nếu máy/đầu đọc gửi webhook trực tiếp trong LAN, QLGym vẫn nhận sự kiện tại:

```text
POST http://<IP-may-tinh>:8765/api/face-events
Header: X-Device-Token: <token>  (chỉ bắt buộc khi đặt biến môi trường QLGYM_FACE_TOKEN; không đặt token thì app nhận sự kiện từ IP nội bộ trong LAN)
Body JSON chứa mã người dùng, ví dụ: {"external_member_id":"HV0001"}
```

Payload thực tế tùy model/API của máy; QLGym nhận các khóa mã người dùng phổ biến như `external_member_id`, `member_code`, `person_id`, `user_id`, `face_id`, `employee_id` ở cấp ngoài hoặc trong `data/person/user/employee`. Với dữ liệu DAHAHI, app cũng nhận các khóa như `personcode`, `attenTime`, `attenId`, `attenImage`; ảnh mặt từ DAHAHI sẽ được dùng làm ảnh hội viên nếu hội viên chưa có ảnh.

## Phase 1 gồm

- Đăng nhập cơ bản.
- Hội viên: thêm, sửa, xóa mềm, tìm kiếm, lọc trạng thái/công nợ, hiện ảnh mặt, gói, ngày còn lại và công nợ.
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

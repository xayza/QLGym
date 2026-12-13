# Club Gym Bắc Cường

Club Gym Bắc Cường là phần mềm quản lý phòng gym chạy local trên máy, dữ liệu lưu bằng SQLite.

## Chạy app

Yêu cầu: Python 3.11+.

```powershell
python run.py
```

App tự mở trình duyệt tại `http://127.0.0.1:8765`. Lần đầu mở app trên
DB mới, app bắt tạo mật khẩu quản trị (tên đăng nhập `admin`, không có
mật khẩu mặc định). DB cũ đã có tài khoản thì đăng nhập như cũ.

Trên Windows có thể bấm đúp `run.bat` nếu máy đã cài Python.

## GitHub chạy trực tiếp được không?

GitHub dùng để lưu code và quản lý phiên bản. Bản QLGym hiện tại có backend local và SQLite nên không chạy trực tiếp trên GitHub Pages. Muốn chạy thử, pull code về máy rồi chạy `python run.py` trong VS Code hoặc bấm `run.bat`. Bản giao khách là `QLGym.zip` chạy luôn (giải nén, bấm `QLGym.exe`), xem mục Build ở cuối file.

## Kết nối máy quét mặt DAHAHI

Máy quét mặt của phòng là DAHAHI DAH-1017. Cắm máy vào LAN cùng mạng với máy tính chạy QLGym (WiFi là tùy chọn theo cấu hình máy). Cách nối chính: vào trang **Điểm danh** trong QLGym, nhập website DAHAHI, App key/API Secret Key và mã thiết bị lấy từ tài khoản DAHAHI, bật **Tự đồng bộ DAHAHI**. App sẽ lấy lượt quét từ DAHAHI, đối chiếu mã chấm công với mã hội viên hoặc ô **Mã trên máy quét mặt**, tự check-in/check-out và hiện thông báo hội viên vừa đến ở mọi trang.

Nếu nhà cung cấp DAHAHI cấp API URL riêng, nhập vào ô **API URL**. Nếu máy/đầu đọc gửi webhook trực tiếp trong LAN, QLGym vẫn nhận sự kiện tại:

```text
POST http://<IP-may-tinh>:8765/api/face-events
Header: X-Device-Token: <token>  (chỉ bắt buộc khi đặt biến môi trường QLGYM_FACE_TOKEN; không đặt token thì app nhận sự kiện từ IP nội bộ trong LAN)
Body JSON chứa mã người dùng, ví dụ: {"external_member_id":"HV0001"}
```

Payload thực tế tùy model/API của máy; QLGym nhận các khóa mã người dùng phổ biến như `external_member_id`, `member_code`, `person_id`, `user_id`, `face_id`, `employee_id` ở cấp ngoài hoặc trong `data/person/user/employee`. Với dữ liệu DAHAHI, app cũng nhận các khóa như `personcode`, `attenTime`, `attenId`, `attenImage`; ảnh mặt từ DAHAHI sẽ được dùng làm ảnh hội viên nếu hội viên chưa có ảnh.

## Tính năng hiện có

- Đăng nhập, phân quyền Admin/Nhân viên/PT, nhật ký thao tác.
- Hội viên: thêm, sửa, xóa mềm, tìm kiếm, lọc trạng thái/công nợ, hiện ảnh mặt, gói, ngày còn lại và công nợ.
- Gói tập: thêm, sửa, xóa mềm, giá, thời hạn, số buổi.
- Khuyến mại: set chương trình từ ngày đến ngày, giảm theo %/tiền cố định hoặc tặng thêm ngày tập; đăng ký vào ngày đang chạy khuyến mại thì tự áp dụng ưu đãi tốt nhất.
- Đăng ký gói: đăng ký, gia hạn xếp hàng, đổi gói trừ giá trị chưa dùng, bảo lưu/mở bảo lưu, chuyển nhượng, hủy gói hoàn tiền phần chưa dùng, cảnh báo sắp hết hạn.
- Thanh toán: hóa đơn, thu tiền mặt/chuyển khoản, công nợ, lịch sử; mã QR ngân hàng (VietQR) theo hóa đơn và tự ghi thu khi tiền về qua SePay (cần nhập mã ngân hàng, số tài khoản, tên tài khoản và mã SePay ở trang Thanh toán).
- Điểm danh tự động: app nhận quét mặt ở mọi trang, quét xong tự check-in/check-out và hiện thông báo đúng hội viên/thông tin trên màn hình; vẫn có điểm danh thủ công dự phòng. Nút Đóng cửa check-out hết mọi người còn trong phòng rồi tắt app.
- Bán hàng tại quầy (sản phẩm, tồn kho), chi phí, báo cáo doanh thu/lợi nhuận và xuất CSV.
- Tổng quan: hội viên, doanh thu, check-in hôm nay, gói phổ biến.
- Sao lưu: tự sao lưu xoay vòng theo ngày trong `data/backups/`, admin tải được file sao lưu `.db` từ app.

## Bàn giao khách + test máy quét LAN

Yêu cầu tối thiểu máy khách: Windows 10 64-bit, RAM 4GB trở lên, trống
đĩa 500MB. App nhẹ (Python stdlib + SQLite, mở trình duyệt mặc định sẵn
có, không thư viện nặng); tự quét mạng có trần song song và giãn cách
2 phút để không ăn CPU trên máy yếu.


Bản giao khách sạch dữ liệu: cài mới DB trống, không hội viên/gói mẫu,
không nút quét giả lập. Test máy quét đúng 4 bước:

1. Cắm nguồn + dây LAN cho máy quét cùng mạng với máy tính.
2. Mở app, vào **Điểm danh** xem trạng thái kết nối máy quét.
3. Quét thử một khuôn mặt.
4. Không được thì bấm **Xuất chẩn đoán kết nối** và gửi file cho kỹ thuật.

Máy quét FaceId kết nối TCP/IP trực tiếp cổng 4370 (chuẩn ZKTeco):
app tự dò mọi subnet hiện tại, tự kết nối lấy log mới từ mốc đã nhập
(không đổ lịch sử cũ), đổi mạng/IP vẫn tự tìm lại. Chưa test máy
thật tại phòng khách; khách test theo 4 bước trên, lỗi thì gửi file
chẩn đoán.

## Kiểm thử

```powershell
python -m unittest discover -s tests
```

## Dữ liệu

Chạy dev: database tại `data/qlgym.db`. Bản đóng gói: dữ liệu ở
`%APPDATA%\QLGym` tách khỏi thư mục cài, tự chuyển DB cũ
`data/qlgym.db` nếu có; cập nhật/gỡ cài đặt mặc định giữ dữ liệu.
`QLGYM_DB` vẫn ghi đè được. Không commit file database lên GitHub.
Cập nhật bản zip (giải nén đè thư mục cũ) và gỡ bỏ (xóa thư mục)
đều giữ nguyên dữ liệu ở `%APPDATA%\QLGym`.

## Build bản ZIP chạy luôn trên Windows (bản giao khách)

Chỉ cần Python 3.11+ 64-bit trên máy build, không cần Inno Setup.
Một lệnh:

```powershell
git pull
build\build-zip.bat
```

Ra `dist\QLGym.zip`, gửi file này cho khách. Khách giải nén ra thư
mục bất kỳ, bấm `QLGym.exe` là chạy (trong zip có `HƯỚNG DẪN.txt`),
lần đầu tạo mật khẩu quản trị, cắm máy quét cùng mạng LAN. Bản zip
không cài đặt nên không có mục trong Control Panel; gỡ bằng cách
xóa thư mục đã giải nén, muốn xóa sạch dữ liệu thì xóa thêm
`%APPDATA%\QLGym`. Exe chạy từ thư mục giải nén bất kỳ, dữ liệu
tách riêng ở `%APPDATA%\QLGym`.

Cập nhật: nút **Kiểm tra cập nhật > Cập nhật** trong app tải
`QLGym.zip` mới từ GitHub Releases về thư mục Downloads; đóng app
hẳn, giải nén đè lên thư mục QLGym cũ, mở lại `QLGym.exe`, dữ liệu
giữ nguyên. Phát hành bản mới thì đính kèm `QLGym.zip` vào GitHub
Release (tag dạng `v1.1.0`, tăng `APP_VERSION` trong
`app/version.py` trước khi build).

## Build QLGym-Setup.exe (tùy chọn phụ)

Đường Setup/Inno giữ làm tùy chọn phụ, không phải bản giao chính.
Cần Python 3.11+ và Inno Setup 6 trên máy build:

```powershell
build\build.bat
```

Ra `dist\QLGym-Setup.exe` (cài per-user không cần admin, shortcut
Desktop/Start Menu, hiện trong Control Panel > Programs and Features
và Settings > Apps, gỡ cài đặt hỏi giữ/xóa dữ liệu, mặc định giữ).
Chưa build thử trên Windows từ máy dev Linux này.


// LAN zero-config UI: trạng thái khách thấy + không còn giả lập.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.join(__dirname, '../../app/static/app.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../../app/static/index.html'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('missing ' + re); return m[0]; }
const lanText = eval(grab(/function lanStatusText\(info\) \{[\s\S]*?\n\}/) + '; lanStatusText');
if (lanText(null) !== 'Đang tìm máy quét…') throw new Error('searching text');
if (!lanText({ status: 'found', device_ip: '192.168.1.50' }).includes('Đã kết nối máy quét (192.168.1.50)')) throw new Error('found text');
if (lanText({ status: 'not_found' }) !== 'Chưa thấy máy quét') throw new Error('not found text');
for (const needle of ['lanScanBtn', 'lanDiagnosticsBtn', 'Xuất chẩn đoán kết nối',
  'Cắm nguồn + dây LAN', 'Quét thử một khuôn mặt', 'setupConfirmWrap']) {
  if (!html.includes(needle)) throw new Error('index thiếu ' + needle);
}
if (html.includes('simulateScanBtn') || src.includes('simulateScanBtn')) {
  throw new Error('bản giao khách còn nút quét giả lập');
}
if (html.includes('admin123')) throw new Error('còn mật khẩu mặc định trên giao diện');
for (const needle of ['/api/lan-device/live-view',
  '/api/lan-device/live-frame?t=', 'Hình trực tiếp từ máy quét',
  'Máy chưa cấp hình trực tiếp', 'stopScannerLive']) {
  if (!src.includes(needle)) throw new Error('app.js thiếu ' + needle);
}
console.log('lan device OK');

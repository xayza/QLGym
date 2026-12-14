// Audit 6 (cập nhật 2026-12-14): camera máy tính đã gỡ hẳn khỏi bản
// khách theo lệnh Sếp; mặt hội viên chỉ lấy kết quả từ máy quét
// DAH-1017, không còn frameQuality/getUserMedia trong app.
const fs = require('fs');
const src = fs.readFileSync(
  require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
for (const gone of ['getUserMedia', 'frameQuality', 'showCameraEnroll',
  'enrollVideo', 'skipCameraEnroll']) {
  const ok = !src.includes(gone);
  console.log(`${ok ? 'OK' : 'FAIL'}: không còn ${gone}`);
  if (!ok) failed += 1;
}
const okManual = src.includes('manualMemberEntry()')
  && src.includes('Nhập tay không quét');
console.log(`${okManual ? 'OK' : 'FAIL'}: còn đường nhập tay không quét`);
if (!okManual) failed += 1;
if (failed) process.exit(1);
console.log('camera removed OK');

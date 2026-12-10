// Vòng 65: hội viên bảo lưu/xếp hàng/hết buổi vẫn hiện gói hiện tại ở
// danh sách + hồ sơ (không "Chưa có gói"), nút tập thử chỉ hiện khi
// chưa từng tập thử và chưa có gói, thanh toán hồ sơ ghi hóa đơn đã hủy,
// ngày đi tập còn lượt mở hiện "đang trong phòng".
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('danh sách + hồ sơ dùng current_subscription', () => {
  if (!src.includes('current_subscription')) {
    throw new Error('chưa dùng current_subscription cho gói bảo lưu/xếp hàng/hết buổi');
  }
  const remaining = src.match(/function memberRemaining[\s\S]*?\n\}/);
  if (!remaining || !remaining[0].includes('current_subscription')) {
    throw new Error('memberRemaining chưa xét current_subscription');
  }
});

check('nút tập thử không hiện khi đã từng tập thử/có gói', () => {
  if (!src.includes('trial_until') || !/startTrialPrompt[\s\S]{0,200}trial/.test(src)
      && !/trial_until[\s\S]{0,200}startTrialPrompt/.test(src)) {
    throw new Error('nút tập thử chưa xét trial_until');
  }
});

check('thanh toán hồ sơ ghi hóa đơn đã hủy', () => {
  const recent = src.match(/const recentPayments[\s\S]*?;\n/);
  if (!recent || !recent[0].includes('invoice_status')) {
    throw new Error('thanh toán gần đây chưa ghi trạng thái hóa đơn');
  }
});

check('ngày đi tập còn lượt mở hiện đang trong phòng', () => {
  const list = src.match(/const attendanceList[\s\S]*?;\n/);
  if (!list || !list[0].includes('has_open')) {
    throw new Error('attendanceList chưa xét has_open');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit65 JS OK');

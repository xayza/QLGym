// Vòng 158 GH1: giờ thanh toán ở hồ sơ hội viên lệch +7 tiếng.
//
// Server member_detail đã đổi paid_at về giờ địa phương
// (_localize_times ở app/services.py, như checkin/invoice trong cùng
// hồ sơ), nhưng openMemberDetail vẫn bọc thêm fmtUtcToLocal (dành cho
// trang Thanh toán, nơi list_payments trả paid_at UTC nguyên văn).
// Thanh toán 10:00 giờ VN hiện 17:00, thanh toán 18:30 nhảy sang
// 01:30 ngày hôm sau. Lỗi chỉ lộ ở múi giờ khác UTC nên harness này
// tự chạy lại dưới Asia/Bangkok khi offset đang là 0.
if (new Date().getTimezoneOffset() !== -420) {
  const { spawnSync } = require('child_process');
  const result = spawnSync(process.execPath, [__filename], {
    env: { ...process.env, TZ: 'Asia/Bangkok' },
    stdio: 'inherit',
  });
  process.exit(result.status ?? 1);
}

const fs = require('fs');
const assert = require('assert');
const src = fs.readFileSync(
  require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('không tìm thấy: ' + re);
  return m[0];
}
const helpers = [
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/),
  grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function invoiceCodeText\(value, invoiceId\) \{[\s\S]*?\n\}/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/const legacyNumber = [^\n]+/).replace(/^const /, 'var '),
  grab(/const nonnegativeInt = [^\n]+/).replace(/^const /, 'var '),
  grab(/const money = [^\n]+/).replace(/^const /, 'var '),
  grab(/const asObjectList = [^\n]+/).replace(/^const /, 'var '),
].join('\n');
eval(helpers);
// Dòng hiển thị thật trong openMemberDetail, không viết lại.
const recentPaymentsLine = grab(/const recentPayments = asObjectList\(detail\.payments\)[\s\S]*?\.join\(''\) \|\| '<p class="empty-state">Chưa có thanh toán\.<\/p>';/);

function renderDetailPayments(payments) {
  const detail = { payments };
  return eval(
    recentPaymentsLine
      .replace('const recentPayments = ', '')
      .replace(/;$/, ''),
  );
}

// Trang Thanh toán nhận paid_at UTC nguyên văn: đổi một lần là đúng.
assert.strictEqual(
  fmtUtcToLocal(legacyDateTimeText('2026-12-10 03:00:00')),
  '2026-12-10 10:00:00',
  'trang Thanh toán: 03:00 UTC phải hiện 10:00 giờ VN',
);

// Hồ sơ nhận paid_at đã về giờ địa phương: không được đổi lần nữa.
let html = renderDetailPayments([{
  paid_at: '2026-12-10 10:00:00',
  invoice_code: 'HD000001',
  invoice_status: 'paid',
  amount_vnd: 300000,
}]);
assert.ok(
  html.includes('2026-12-10 10:00:00'),
  'hồ sơ: thanh toán 10:00 giờ VN phải hiện 10:00, nhận được: ' + html,
);
assert.ok(
  !html.includes('17:00:00'),
  'hồ sơ: không được cộng thêm 7 tiếng, nhận được: ' + html,
);

// Thanh toán buổi tối không được nhảy sang ngày hôm sau.
html = renderDetailPayments([{
  paid_at: '2026-12-10 18:30:00',
  invoice_code: 'HD000002',
  invoice_status: 'partial',
  amount_vnd: 100000,
}]);
assert.ok(
  html.includes('2026-12-10 18:30:00'),
  'hồ sơ: thanh toán 18:30 phải ở đúng ngày 10/12, nhận được: ' + html,
);
assert.ok(
  !html.includes('2026-12-11'),
  'hồ sơ: không được nhảy sang ngày 11/12, nhận được: ' + html,
);

console.log('test_audit158_member_payments: OK');

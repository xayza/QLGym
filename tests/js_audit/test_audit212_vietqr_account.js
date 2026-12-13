// Vòng 212: tài khoản VietQR nhóm nghìn đuôi 000 (123.456.000) ở form
// bị cắt thành 123456 lưu sai tài khoản nhận tiền, lệch bản sửa server.
const fs = require('fs');
const path = require('path');
// Chạy được cả từ thư mục audit lẫn tests/js_audit.
const candidates = [
  path.resolve(__dirname, '../../app/static/app.js'),
  path.resolve(__dirname, '../qlgym-app/app/static/app.js'),
];
const src = fs.readFileSync(candidates.find((p) => fs.existsSync(p)), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /function vietqrAccountText\(value\) \{[\s\S]*?\n\}/,
];
check('vietqrAccountText nhóm đuôi 000', () => {
  eval(HELPERS.map(grab).join('\n'));
  const cases = [
    ['123.456.000', '123456000'], ['123,456,000', '123456000'],
    ['1.234.000', '1234000'],
    // Guard thập phân toàn 0 / lẻ thật giữ nguyên như vòng 211.
    ['123456.000', '123456'], ['123456.00', '123456'],
    ['123.456.00', '123456'], ['123456.50', '123456.50'],
    ['123,456', '123456'],
  ];
  for (const [input, expected] of cases) {
    const got = vietqrAccountText(input);
    if (got !== expected) throw new Error(`${input} -> ${got}, kỳ vọng ${expected}`);
  }
});
if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit212_vietqr_account');

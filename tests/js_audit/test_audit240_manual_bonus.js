// Vòng 240 — tặng ngày tùy ý: form đăng ký gói cho khách vé ngày
// cũng có ô tặng thêm ngày và gửi manual_bonus_days; form đổi gói
// hiện preview hết hạn gồm ngày tặng khi gõ.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
const convertFn = src.slice(src.indexOf('function convertDayTicketLead'),
  src.indexOf('function renderReports'));
check('convert lead has manual bonus field',
  convertFn.includes('manualBonusField()'), true);
check('convert lead sends manual bonus',
  /manual_bonus_days: Number\(formData\.manual_bonus_days/.test(convertFn), true);
const changeFn = src.slice(src.indexOf('function changeSubscription'),
  src.indexOf('function syncPaymentAmount'));
check('change form has preview', changeFn.includes('changePreview'), true);
check('change preview updater exists',
  src.includes('function updateChangePreview'), true);

if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit240 manual bonus');

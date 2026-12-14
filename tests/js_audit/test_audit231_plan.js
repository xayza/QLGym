// Vòng 231 — is_active nhãn tiếng Việt mới (đang mở/còn mở bán/hoạt
// động là đang bán; tạm khóa/hết bán/không còn bán là ngưng) và
// status gói tiếng Việt mới (còn hạn/đã hết hạn/đã hủy gói) canonical
// như server.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'legacyBool',
  'subscriptionStatus']
  .map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('active dang mo', legacyBool('đang mở'), true);
check('active con mo ban', legacyBool('còn mở bán'), true);
check('active hoat dong', legacyBool('hoạt động'), true);
check('active tam khoa', legacyBool('tạm khóa'), false);
check('active da khoa', legacyBool('đã khóa'), false);
check('active het ban', legacyBool('hết bán'), false);
check('active khong con ban', legacyBool('không còn bán'), false);
check('status con han', subscriptionStatus('còn hạn'), 'active');
check('status chua het han', subscriptionStatus('chưa hết hạn'), 'active');
check('status dang con han', subscriptionStatus('đang còn hạn'), 'active');
check('status da het han', subscriptionStatus('đã hết hạn'), 'expired');
check('status qua han', subscriptionStatus('quá hạn'), 'expired');
check('status da huy goi', subscriptionStatus('đã hủy gói'), 'cancelled');
check('status huy roi', subscriptionStatus('hủy rồi'), 'cancelled');
check('status da doi roi', subscriptionStatus('đã đổi rồi'), 'changed');
check('status active plain', subscriptionStatus('active'), 'active');

if (failed) process.exit(1);
console.log('audit231 plan OK');

// Vòng 201 — status đăng ký 'canceled' (một chữ l) là đã hủy như server.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'subscriptionStatus']
  .map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('canceled', subscriptionStatus('canceled'), 'cancelled');
check('Canceled spaced', subscriptionStatus(' Canceled '), 'cancelled');
check('fullwidth canceled', subscriptionStatus('ｃａｎｃｅｌｅｄ'), 'cancelled');
check('cancelled', subscriptionStatus('cancelled'), 'cancelled');
check('active', subscriptionStatus('ACTIVE'), 'active');
check('changed', subscriptionStatus('changed'), 'changed');
check('expired', subscriptionStatus('expired'), 'expired');

if (failed) process.exit(1);
console.log('audit201 subscription canceled OK');

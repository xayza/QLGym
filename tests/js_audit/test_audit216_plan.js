// Vòng 216 — gói/đăng ký: số/ngày dấu tổ hợp, trạng thái tiếng Việt,
// tên gói ký hiệu khớp server.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('missing ' + re);
  return m[0];
}
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function memberLockedBool\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = \(value\) => \{[^\n]+\};/)
    .replace('const legacyNumber', 'var legacyNumber'),
  grab(/const nonnegativeInt = \(value\) => \{[^\n]+\};/)
    .replace('const nonnegativeInt', 'var nonnegativeInt'),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function subscriptionStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
  grab(/function planDisplayName\(plan\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateText\(value\) \{[\s\S]*?\n\}/),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('plan symbol name', planDisplayName({ name: '⭐', duration_months: 1 }), '⭐');
check('legacyNumber combining price', legacyNumber('300000\u0301'), 300000);
check('nonnegativeInt sessions VS', nonnegativeInt('10\ufe0f'), 10);
check('legacyId combining', legacyId('7\u0301'), 7);
check('legacyNumber fraction guard', Number.isNaN(legacyNumber('100.5\u0301')), false);
check('status dang tap', subscriptionStatus('đang tập'), 'active');
check('status da huy', subscriptionStatus('đã hủy'), 'cancelled');
check('status da doi', subscriptionStatus('đã đổi'), 'changed');
check('status het han', subscriptionStatus('hết hạn'), 'expired');
check('status canceled guard', subscriptionStatus('canceled'), 'cancelled');
check('plan dang ban', planIsActive({ is_active: 'đang bán' }), true);
check('plan mo ban', planIsActive({ is_active: 'mở bán' }), true);
check('plan ngung ban', planIsActive({ is_active: 'ngưng bán' }), false);
check('date acute', legacyDateText('2026-12-12\u0301'), '2026-12-12');
check('date en dash', legacyDateText('12–12–2026'), '2026-12-12');
check('date middle dot', legacyDateText('12·12·2026'), '2026-12-12');
check('date garbage guard', legacyDateText('32–12–2026'), '32-12-2026');

if (failed) process.exit(1);
console.log('audit216 plan OK');

// Vòng 126: gói/đăng ký sâu lần bảy — is_active đời cũ '2' là đang
// bán như server, version/số buổi nhóm nghìn hiện đúng trong form/bảng.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /function planIsActive\(plan\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
];
const helpers = () => HELPERS.map(grab).join('\n');

check('form gói is_active 2 đang bán, version nhóm nghìn', () => {
  eval([helpers(), grab(/function planForm\(plan = \{\}\) \{[\s\S]*?\n\}/)].join('\n'));
  const html = planForm({
    version: '1.000', duration_months: '６', price_vnd: '300.000',
    session_limit: '1.000', is_active: '2',
  });
  if (!html.includes('value="1000"')) throw new Error('version sai: ' + html);
  if (!html.includes('value="6"')) throw new Error('thời hạn sai: ' + html);
  if (!html.includes('value="300000"')) throw new Error('giá sai: ' + html);
  if (!/name="is_active"[^>]*checked/.test(html)) {
    throw new Error('is_active 2 không tick đang bán: ' + html);
  }
});

check('legacyBool số chữ', () => {
  eval(helpers());
  if (!legacyBool('2') || !legacyBool('２') || legacyBool('0')
      || legacyBool('false')) {
    throw new Error('legacyBool lệch server');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit126_plan_subscription');

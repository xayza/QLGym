// Vòng 225 — lượt ra ghi giờ tương lai đời cũ vẫn là đang trong
// phòng như hồ sơ server; lượt ra đã qua/lượt vào tương lai thì không.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  const m = src.match(
    new RegExp('function ' + name + '\\([\\s\\S]*?\\n\\}'));
  if (!m) throw new Error('missing fn ' + name);
  return m[0];
}
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name
    + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceResult',
  'legacyDateTimeText', 'checkoutValue', 'isInsideNow']
  .map(grabFn).join('\n'));
function localText(offsetDays, hour) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
    + ` ${p(hour)}:00:00`;
}
check('future checkout still inside', isInsideNow({
  result: 'accepted', checkin_at: localText(-1, 10),
  checkout_at: localText(1, 10)}) === true);
check('past checkout not inside', isInsideNow({
  result: 'accepted', checkin_at: localText(-1, 10),
  checkout_at: localText(-1, 11)}) === false);
check('open checkin inside', isInsideNow({
  result: 'accepted', checkin_at: localText(-1, 10),
  checkout_at: null}) === true);
check('future checkin not inside', isInsideNow({
  result: 'accepted', checkin_at: localText(1, 10),
  checkout_at: null}) === false);
check('garbage checkout not inside', isInsideNow({
  result: 'accepted', checkin_at: localText(-1, 10),
  checkout_at: 'rác'}) === false);
if (failures) process.exit(1);
console.log('audit225 report/bell JS OK');

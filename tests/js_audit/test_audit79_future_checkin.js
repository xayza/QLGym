// Vòng 79: lượt mở ghi ngày mai (dữ liệu cũ/đồng hồ lệch) không phải
// người đang trong phòng; lượt lệch ít phút vẫn tính như server ân hạn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
eval(grab(/function isInsideNow\(checkin\) \{[\s\S]*?\n\}/));

const fmt = (d) => {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};
const now = Date.now();
if (!isInsideNow({ checkin_at: fmt(new Date(now - 3600e3)), checkout_at: null })) {
  throw new Error('lượt mở 1 giờ trước phải đang trong phòng');
}
if (!isInsideNow({ checkin_at: fmt(new Date(now + 5 * 60e3)), checkout_at: null })) {
  throw new Error('lượt lệch đồng hồ 5 phút phải được ân hạn');
}
if (isInsideNow({ checkin_at: fmt(new Date(now + 86400e3)), checkout_at: null })) {
  throw new Error('lượt mở ngày mai bị tính đang trong phòng');
}
if (isInsideNow({ checkin_at: fmt(new Date(now - 3600e3)), checkout_at: fmt(new Date(now)) })) {
  throw new Error('lượt đã ra bị tính đang trong phòng');
}
if (isInsideNow({ checkin_at: '9999-99-99 99:99:99', checkout_at: null })) {
  throw new Error('giờ rác bị tính đang trong phòng');
}
for (const needle of [
  'state.checkins.filter((c) => isInsideNow(c))',
  "if (state.checkinFilter === 'inside') return isInsideNow(c);",
  'state.checkins.some((c) => legacyId(c.member_id) === legacyId(m.id) && legacyId(m.id) > 0 && isInsideNow(c))',
]) {
  if (!src.includes(needle)) throw new Error('chưa dùng isInsideNow: ' + needle);
}
console.log('audit79 OK: lượt tương lai không tính đang trong phòng');

// Vòng 115: điểm danh/quét mặt dạng biến thể lúc app đang chạy
// (result/source toàn giác, checkout_at 'false', giờ dd-mm-yyyy/AM-PM)
// không được hiện sai trạng thái trong phòng/mặt lạ/toast.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.join(__dirname, '..', '..', 'app', 'static', 'app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}

function grab(name) {
  const re = new RegExp(`function ${name}\\s*\\([\\s\\S]*?\\n\\}\\n`);
  const m = src.match(re);
  if (!m) throw new Error(`missing function ${name}`);
  return m[0];
}
function grabConst(name) {
  const m = src.match(new RegExp(`const ${name} = .*;`));
  if (!m) throw new Error(`missing const ${name}`);
  return m[0];
}
function grabOpt(name) {
  try { return grab(name); } catch (e) { return ''; }
}

const fullwidth = s => s.replace(/[!-~]/g,
  c => String.fromCharCode(c.charCodeAt(0) + 0xFEE0));
const now = new Date();
const pad = n => String(n).padStart(2, '0');
const ddmm = `${pad(now.getDate())}-${pad(now.getMonth() + 1)}-${now.getFullYear()} `
  + `${pad(now.getHours())}:${pad(now.getMinutes())}:00`;

const elements = {};
global.document = {
  querySelector(sel) {
    if (!elements[sel]) elements[sel] = { innerHTML: '', textContent: '' };
    return elements[sel];
  },
  querySelectorAll() { return []; },
};
global.state = {
  members: [], checkins: [], faceEvents: [], checkinSourceFilter: 'face',
  checkinSearch: '', checkinFilter: 'face', checkinSearchResults: null, user: { role: 'admin' }, dashboard: {},
};
global.$ = sel => global.document.querySelector(sel);
global.toast = () => {};
global.fmtDate = v => String(v || '').slice(0, 10);
global.fmtDateTime = v => String(v || '').replace('T', ' ').slice(0, 19);
global.memberAvatar = () => '<img>';
global.emptyRow = (cols, msg) => `<tr><td colspan="${cols}">${msg}</td></tr>`;
global.badge = (label) => `<span>${label}</span>`;

const code = [
  grab('cleanLegacyText'), grab('cleanLegacyKey'), grab('memberStatusValue'), grab('legacyBool'), grab('esc'),
  grabConst('legacyNumber'), grabConst('nonnegativeInt'), grab('legacyId'), grab('legacyDateText'),
  grabOpt('faceResult'), grabOpt('checkinSource'),
  grabOpt('legacyDateTimeText'), grabOpt('checkoutValue'),
  grabConst('asObjectList'), grab('isInsideNow'), grab('dedupeUnknownFaces'),
  grab('latestUnknownFace'), grab('trimScanToastQueue'),
  grab('localDateText'), grab('table'), grab('initials'),
  grab('avatarHtml'), grab('memberCell'), grab('memberCellButton'),
  grab('renderCheckins'),
].join('\n');
eval(code + `
;global.__fns = { isInsideNow, dedupeUnknownFaces, latestUnknownFace,
  trimScanToastQueue, renderCheckins };`);
const f = global.__fns;

let failed = 0;
function check(name, cond) {
  if (!cond) { console.log('FAIL', name); failed += 1; }
}

const openRow = {
  id: fullwidth('7'), member_id: fullwidth('1'),
  member_name: 'Member115', member_code: 'HV0001',
  plan_name: fullwidth('1 thang'), source: fullwidth('face'),
  result: fullwidth('accepted'), checkin_at: ddmm,
  checkout_at: 'false', note: '',
};
check('variant open is inside', f.isInsideNow(openRow) === true);
check('variant rejected not inside', f.isInsideNow({
  ...openRow, result: fullwidth('rejected') }) === false);
check('real checkout not inside', f.isInsideNow({
  ...openRow, checkout_at: ddmm }) === false);

const unknown = [{
  id: fullwidth('9'), result: fullwidth('rejected'),
  external_member_id: fullwidth('FACE115'), member_id: 'false',
  member_exists: 'false', occurred_at: ddmm,
}];
check('variant unknown kept',
  f.dedupeUnknownFaces(unknown).length === 1);
global.state.faceEvents = unknown;
const latest = f.latestUnknownFace();
check('variant latest unknown found', !!latest);
check('variant latest external normalized',
  !!latest && latest.external_member_id === 'FACE115');

const queue = [
  { id: 1, result: fullwidth('rejected') },
  { id: 2, result: 'checkin' }, { id: 3, result: 'checkin' },
  { id: 4, result: 'checkin' }, { id: 5, result: 'checkin' },
  { id: 6, result: 'checkin' }, { id: 7, result: 'checkin' },
];
f.trimScanToastQueue(queue);
check('variant rejected kept in toast queue',
  queue.some(e => e.id === 1));

global.state.checkins = [openRow];
f.renderCheckins();
const html = elements['#checkinsTable'].innerHTML;
check('render variant face source', html.includes('Quét mặt'));
check('render variant inside badge', html.includes('Đang trong phòng'));
check('render variant checkout id', html.includes('checkout(7)'));
check('render variant member id', html.includes('openMemberDetail(1)'));
check('render variant plan normalized', html.includes('1 thang'));

if (failed) { console.log(failed + ' failed'); process.exit(1); }
console.log('audit115 face runtime OK');

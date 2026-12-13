// Vòng 95: hồ sơ hội viên sai dạng mảng (invoices/payments/sales/
// measurements dạng object/chuỗi) không làm vỡ modal; chỉ số chỉ có
// chiều cao hiện đủ chiều cao thay vì dòng trống.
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

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
const money = (v) => `${Number(v || 0).toLocaleString('vi-VN')}đ`;

(async () => {
  await check('hồ sơ mảng sai dạng + chỉ số chiều cao', async () => {
    const state = { user: { role: 'admin' } };
    let memberDetailSeq = 0;
    let detailMember = null;
    const statusText = { active: 'Đang tập' };
    const ICONS = { tag: '<svg></svg>' };
    function badge(s) { return `<span>${esc(s)}</span>`; }
    function avatarHtml() { return '<span></span>'; }
    function memberRemaining() { return '10 ngày'; }
    function isInsideNow() { return false; }
    function localDateText() { return '2026-12-09'; }
    function toast(msg) { throw new Error('toast lỗi: ' + msg); }
    let modalHtml = '';
    function openModal(title, html) { modalHtml = html; }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    let call = 0;
    async function api() {
      call += 1;
      if (call === 1) {
        return {
          member: { id: 1, full_name: 'Nam', code: 'HV1', phone: '0901', status: 'active', face_status: 'Đã nhận', debt_vnd: 0 },
          subscriptions: 'sai dạng', invoices: { id: 3 }, checkins: null,
          payments: 'sai dạng', face_events: 42, sales: { id: 1 },
          measurements: 'sai dạng', attendance: 'sai dạng',
          open_checkin: null,
        };
      }
      return {
        member: { id: 1, full_name: 'Nam', code: 'HV1', phone: '0901', status: 'active', face_status: 'Đã nhận', debt_vnd: 0 },
        subscriptions: [], invoices: [], checkins: [], payments: [],
        face_events: [], sales: [],
        measurements: [{ measured_on: '2026-12-09', height_cm: 170 }],
        attendance: { total_days: 0, total_visits: 0, days_this_month: 0, current_streak_days: 0, dates: [] },
        open_checkin: null,
      };
    }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
      grab(/const finiteNumber = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await openMemberDetail(1);
    if (!modalHtml.includes('Nam')) throw new Error('hồ sơ sai dạng không mở được');
    await openMemberDetail(1);
    if (!modalHtml.includes('170cm')) {
      throw new Error('chỉ số chiều cao không hiện: ' + modalHtml.slice(modalHtml.indexOf('Chỉ số'), modalHtml.indexOf('Chỉ số') + 300));
    }
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit95 member detail');
})();

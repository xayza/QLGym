// Vòng 141: gia hạn khi không còn gói đang bán vẫn mở modal gửi
// plan_id 0; chuyển nhượng liệt kê cả người bán/người bị khóa;
// bảo lưu/hủy gói đã cũ vẫn mở modal thay vì báo làm mới.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

try {
  const state = {
    token: 't', modalSeq: 0,
    subscriptions: [{ id: 1, member_id: 1, plan_id: 1, status: 'active' }],
    plans: [{ id: 1, duration_months: 1, price_vnd: 300000, is_active: 0 }],
    members: [
      { id: 1, full_name: 'Seller', code: 'HV1', is_locked: 0, status: 'active' },
      { id: 2, full_name: 'Locked', code: 'HV2', is_locked: 1, status: 'locked' },
      { id: 3, full_name: 'Buyer', code: 'HV3', is_locked: 0, status: 'active' },
    ],
    promotions: [],
  };
  let modalHtml = '';
  let toasts = [];
  function toast(msg, isError) { toasts.push([msg, isError]); }
  function openModal(title, html) { modalHtml = html; }
  function planOptions() { return ''; }
  function promotionOptions() { return ''; }
  function scheduleAfterModal() {}
  function openMemberDetail() {}
  function money(v) { return String(v); }
  function nonnegativeInt(v) { const n = Number(v); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; }
  async function api() { return {}; }
  const helpers = [
    'cleanLegacyText', 'cleanLegacyKey', 'memberStatusValue', 'legacyBool', 'planIsActive',
  ].map((n) => grab(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'))).join('\n')
    + '\n' + grab(/function legacyId\(value\) \{[^\n]+\}/)
    + '\n' + grab(/function memberOptions\([^\n]+/);
  eval([
    helpers,
    grab(/function freezeSubscription\(id\) \{[\s\S]*?\n\}/),
    grab(/function cancelSubscription\(id\) \{[\s\S]*?\n\}/),
    grab(/function transferSubscription\(id\) \{[\s\S]*?\n\}/),
    grab(/function renewSubscription\(id\) \{[^\n]+/),
  ].join('\n'));

  // Gia hạn nhưng mọi gói đã ngưng bán: báo rõ, không mở modal rỗng.
  renewSubscription(1);
  if (modalHtml || !toasts.some(([m, e]) => e && /gói/i.test(m))) {
    failures.push('gia hạn không còn gói đang bán vẫn mở modal: ' + modalHtml);
  }
  // Chuyển nhượng: chỉ hội viên nhận hợp lệ (không người bán/khóa).
  toasts = []; modalHtml = '';
  transferSubscription(1);
  if (!modalHtml.includes('value="3"')
      || modalHtml.includes('value="1"') || modalHtml.includes('value="2"')) {
    failures.push('chuyển nhượng liệt kê người bán/bị khóa: ' + modalHtml);
  }
  // Gói đã cũ không còn trong state: báo làm mới, không mở modal.
  for (const fn of [freezeSubscription, cancelSubscription, transferSubscription]) {
    toasts = []; modalHtml = '';
    fn(999);
    if (modalHtml || !toasts.some(([m, e]) => e && /Làm mới/.test(m))) {
      failures.push(fn.name + ' gói đã cũ vẫn mở modal: ' + modalHtml);
    }
  }
} catch (e) {
  failures.push(e.message);
}
if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit141_plan_lifecycle');

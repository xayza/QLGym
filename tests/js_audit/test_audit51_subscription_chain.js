// Vòng 51: bảng đăng ký không hiện nút gia hạn/đổi/mở bảo lưu cho gói
// đã hủy/đổi, gói xếp hàng chưa bắt đầu không hiện nút bảo lưu, nhãn
// nhật ký gói tập đủ create/update/delete_plan.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const today = new Date();
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const future = iso(new Date(today.getFullYear(), today.getMonth(), today.getDate() + 30));
const state = {
  user: { role: 'staff' },
  plans: [],
  subscriptions: [
    { id: 1, member_id: 1, member_name: 'A', member_code: 'HV1', plan_name: '1 tháng', start_date: iso(today), end_date: future, sessions_total: null, sessions_used: 0, promotion_name: '', bonus_days_applied: 0, status: 'changed', frozen_until: future },
    { id: 2, member_id: 2, member_name: 'B', member_code: 'HV2', plan_name: '1 tháng', start_date: future, end_date: future, sessions_total: null, sessions_used: 0, promotion_name: '', bonus_days_applied: 0, status: 'active', frozen_until: null },
  ],
};
const tables = {};
global.$ = (sel) => sel;
function table(sel, _cols, rows) { tables[sel] = rows.join(''); }
const esc = (s) => String(s ?? '');
const money = (v) => `${v}đ`;
const ICONS = new Proxy({}, { get: () => '' });
function memberCellButton(name) { return name; }
function badge(s) { return `[${s}]`; }
function localDateText(d) { return iso(d); }
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function subscriptionStatus[\s\S]*?\n\}/),
  grab(/function planDisplayName[\s\S]*?\n\}/),
  grab(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/),
].join('\n'));
renderSubscriptions();
const html = tables['#subscriptionsTable'];
const changedRow = html.split('<tr>')[1] || '';
const queuedRow = html.split('<tr>')[2] || '';
if (!changedRow.includes('[changed]')) throw new Error('gói đã đổi còn hiện badge bảo lưu: ' + changedRow);
for (const fn of ['renewSubscription(1)', 'changeSubscription(1)', 'resumeSubscription(1)']) {
  if (changedRow.includes(fn)) throw new Error('gói đã đổi còn nút ' + fn);
}
if (queuedRow.includes('freezeSubscription(2)')) throw new Error('gói xếp hàng còn nút bảo lưu');
if (!queuedRow.includes('transferSubscription(2)') || !queuedRow.includes('cancelSubscription(2)')) {
  throw new Error('gói xếp hàng mất nút chuyển/hủy');
}
const labels = grab(/const auditActionText = \{[\s\S]*?\n\};/);
for (const action of ['create_plan', 'update_plan', 'delete_plan']) {
  if (!new RegExp(`\\b${action}:`).test(labels)) throw new Error('thiếu nhãn ' + action);
}
console.log('audit51 OK: nút/badge đăng ký đúng trạng thái, nhãn nhật ký gói tập đủ');

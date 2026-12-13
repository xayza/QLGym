// Vòng 45: báo cáo/tổng quan/chuông — loadAll ghi đè kỳ báo cáo người
// dùng đã chọn bằng báo cáo mặc định tháng này (form giữ kỳ cũ, số liệu
// kỳ mới), hai lượt tải báo cáo chồng nhau lượt cũ ghi đè lượt mới, danh
// sách "đang trong phòng" ở tổng quan lấy từ state.checkins đã lọc tìm
// kiếm nên lệch số đếm của server.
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

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // --- loadAll phải giữ kỳ báo cáo đang chọn trong form ---
  await check('loadAll giữ kỳ báo cáo', async () => {
    const state = { user: { role: 'staff' }, members: [], lastFaceEventId: 0, report: null };
    global.$ = (sel) => sel === '#reportForm'
      ? { elements: { from: { value: '2026-01-01' }, to: { value: '2026-01-31' } } }
      : { value: '' };
    const reportPaths = [];
    async function api(path) {
      if (path.startsWith('/api/reports')) {
        reportPaths.push(path);
        return { from: '2026-01-01', to: '2026-01-31', revenue_vnd: 123 };
      }
      if (path === '/api/device-info' || path.startsWith('/api/settings')) return {};
      return [];
    }
    function renderAll() {}
    let loadAllSeq = 0;
    let reportSeq = 0;
    eval([
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
      grab(/async function loadReport\(from = '', to = ''\) \{[\s\S]*?\n\}/),
      grab(/async function loadAll\(scanOnly = false\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await loadAll();
    if (!reportPaths.length || !reportPaths[0].includes('from=2026-01-01') || !reportPaths[0].includes('to=2026-01-31')) {
      throw new Error('loadAll tải báo cáo không theo kỳ đang chọn: ' + JSON.stringify(reportPaths));
    }
    if (state.report?.revenue_vnd !== 123) throw new Error('state.report không được cập nhật');
  });

  // --- Hai lượt tải báo cáo chồng nhau: lượt cũ không ghi đè lượt mới ---
  await check('loadReport race', async () => {
    const state = { report: null };
    let calls = 0;
    async function api() {
      calls++;
      if (calls === 1) { await sleep(60); return { from: 'cu', revenue_vnd: 111 }; }
      return { from: 'moi', revenue_vnd: 222 };
    }
    let reportSeq = 0;
    eval(grab(/async function loadReport\(from = '', to = ''\) \{[\s\S]*?\n\}/));
    await Promise.all([loadReport('2026-01-01', '2026-01-31'), loadReport('2026-02-01', '2026-02-28')]);
    if (state.report?.revenue_vnd !== 222) {
      throw new Error('báo cáo cũ ghi đè báo cáo mới: ' + JSON.stringify(state.report));
    }
  });

  // --- Tổng quan: danh sách trong phòng lấy từ dữ liệu dashboard ---
  await check('dashboard inside list từ server', async () => {
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '' });
    // state.checkins trống vì đang lọc tìm kiếm ở trang Điểm danh.
    const state = { user: { role: 'staff' }, checkins: [] };
    const base = { total_members: 0, new_members_month: 0, inside_now: 1, checkins_today: 1, frozen_members: 0, expired_members: 0, expiring_soon: [], popular_plans: [], active_promotions: [], birthdays: [], trials: [], low_stock_products: [], revenue_today_vnd: 0, revenue_month_vnd: 0, revenue_year_vnd: 0, active_members: 1 };
    async function api() {
      return {
        ...base,
        inside_list: [{ id: 5, member_id: 7, member_name: 'Trong Phong', member_code: 'HV0007', member_avatar: '', plan_name: '6 tháng', checkin_at: '2026-01-01 08:00:00', checkout_at: null, source: 'face' }],
        recent_checkins_today: [],
      };
    }
    const money = (v) => `${v}đ`;
    const esc = (s) => String(s ?? '');
    const ICONS = new Proxy({}, { get: () => '' });
    function memberCellButton(name) { return name; }
    function localDateText() { return '2026-01-01'; }
    function promotionBenefit() { return ''; }
    let dashboardSeq = 0;
    eval([grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const asObjectList = [^\n]+/), grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await renderDashboard();
    if (!els['#insideNowList'].innerHTML.includes('Trong Phong')) {
      throw new Error('danh sách trong phòng trống dù server đếm 1: ' + els['#insideNowList'].innerHTML.slice(0, 200));
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit45 report dashboard');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });

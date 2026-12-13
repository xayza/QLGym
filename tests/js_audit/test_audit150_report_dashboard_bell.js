// Vòng 150: chuông page biến thể mở đúng trang, báo cáo theo gói
// trùng tên gộp dòng, dashboard sắp hết hạn trùng hội viên/gói phổ
// biến trùng id không đếm/hiện hai lần.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/,
  /function canonicalRole\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const money = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /const finiteNumber = [^\n]+/,
  /const signedInt = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
  /function legacyDateText\(value\) \{[\s\S]*?\n\}/,
  /function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/,
  /function checkoutValue\(checkin\) \{[\s\S]*?\n\}/,
  /const asObjectList = [^\n]+/,
  /function localDateText\(d\) \{[\s\S]*?\n\}/,
];
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

(async () => {
  await check('chuông page biến thể', async () => {
    const state = { notifications: [
      { title: 'Nợ', detail: 'Thu', member_id: null, page: ' Payments ' },
      { title: 'Mặt', detail: 'Gắn', member_id: null, page: 'check\u200bins' },
    ] };
    const pageMeta = { dashboard: [], payments: [], checkins: [] };
    const els = { '#bellBadge': { textContent: '', classList: { toggle() {} } },
      '#bellPanel': { innerHTML: '' } };
    global.$ = (sel) => els[sel];
    eval([...HELPERS.map(grab),
      grab(/function renderBell\(\) \{[\s\S]*?\n\}/)].join('\n'));
    renderBell();
    const html = els['#bellPanel'].innerHTML;
    if (!html.includes("'payments'") || !html.includes("'checkins'")) {
      throw new Error(`page biến thể rơi về dashboard: ${html}`);
    }
  });

  await check('báo cáo theo gói trùng tên gộp', async () => {
    const state = { user: { role: 'staff' }, report: {
      from: '2026-12-01', to: '2026-12-11', revenue_vnd: 300000,
      pos_revenue_vnd: 0, refunds_vnd: 0, expenses_vnd: 0,
      profit_vnd: 300000, new_members: 0, checkins: 0, inside_now: 0,
      by_plan: [
        { plan_name: '1 tháng', invoices: 1, revenue_vnd: 100000 },
        { plan_name: '１ tháng', invoices: 2, revenue_vnd: 200000 },
      ],
      peak_hours: [], at_risk: [], expenses: [],
    } };
    const ICONS = { wallet: '', bag: '', undo: '', receipt: '', chart: '', userPlus: '', scan: '', activity: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '', elements: { from: { value: 'x' }, to: { value: 'y' } } });
    function memberCell() { return ''; }
    function table() {}
    eval([...HELPERS.map(grab),
      grab(/function renderReports\(\) \{[\s\S]*?\n\}/)].join('\n'));
    renderReports();
    const html = els['#reportByPlan'].innerHTML;
    const rows = (html.match(/list-item/g) || []).length;
    if (rows !== 1 || !html.includes('3 hóa đơn') || !html.includes('300.000')) {
      throw new Error(`theo gói trùng tên không gộp: ${html}`);
    }
  });

  await check('dashboard trùng sắp hết hạn/gói phổ biến', async () => {
    const state = { user: { role: 'staff' }, plans: [], checkins: [] };
    let dashboardSeq = 0;
    const ICONS = { users: '', activity: '', scan: '', clock: '', wallet: '', trend: '', tag: '', box: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '' });
    function memberCellButton(name, code, avatar, extra, id) {
      return `<button onclick="openMemberDetail(${id})">${esc(name)} ${esc(extra)}</button>`;
    }
    function promotionDisplayName() { return ''; }
    function promotionBenefit() { return ''; }
    function planIsActive() { return true; }
    const expiring = { id: 1, member_id: 1, member_name: 'A', member_code: 'HV1',
      member_avatar: '', plan_name: '1 tháng', reminder_tier: 'Nhắc gấp',
      end_date: '2026-12-14', days_remaining: 3, bonus_days_applied: 0, phone: '' };
    async function api() {
      return {
        active_members: 1, total_members: 1, new_members_month: 0,
        inside_now: 0, checkins_today: 0, frozen_members: 0,
        expired_members: 0, revenue_today_vnd: 0,
        revenue_month_vnd: 0, revenue_year_vnd: 0,
        expiring_soon: [expiring, { ...expiring, id: 2, member_id: '１' }],
        inside_list: [], recent_checkins_today: [],
        popular_plans: [
          { id: 1, name: '1 tháng', total: 2 },
          { id: '１', name: '1 tháng', total: 3 },
        ],
        active_promotions: [], birthdays: [], trials: [],
        low_stock_products: [],
      };
    }
    eval([...HELPERS.map(grab),
      grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await renderDashboard();
    const stats = els['#statGrid'].innerHTML;
    const expiringHtml = els['#expiringList'].innerHTML;
    const popularHtml = els['#popularPlansList'].innerHTML;
    if ((expiringHtml.match(/list-item/g) || []).length !== 1
        || !stats.includes('<strong>1</strong>')) {
      throw new Error(`sắp hết hạn trùng hội viên: ${stats} ${expiringHtml}`);
    }
    if ((popularHtml.match(/list-item/g) || []).length !== 1
        || !popularHtml.includes('5 lượt')) {
      throw new Error(`gói phổ biến trùng id không gộp: ${popularHtml}`);
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit150 report/dashboard/bell JS OK');
})();

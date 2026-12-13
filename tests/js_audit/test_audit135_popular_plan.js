// Vòng 135: gói phổ biến tên dự phòng "Không rõ gói" không thành
// "Gói Không rõ gói" như báo cáo theo gói đã sửa vòng 105.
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
  await check('gói phổ biến không rõ gói', async () => {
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
    async function api() {
      return {
        active_members: 0, total_members: 0, new_members_month: 0,
        inside_now: 0, checkins_today: 0, frozen_members: 0,
        expired_members: 0, revenue_today_vnd: 0,
        revenue_month_vnd: 0, revenue_year_vnd: 0,
        expiring_soon: [], inside_list: [], recent_checkins_today: [],
        popular_plans: [
          { id: 1, name: 'Không rõ gói', total: 3 },
          { id: 2, name: '\u200b', total: 1 },
          { id: 3, name: '1 tháng', total: 2 },
        ],
        active_promotions: [], birthdays: [], trials: [],
        low_stock_products: [],
      };
    }
    eval([...HELPERS.map(grab),
      grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await renderDashboard();
    const html = els['#popularPlansList'].innerHTML;
    if (html.includes('Gói Không rõ gói')) {
      throw new Error(`tên dự phòng bị tiền tố Gói: ${html}`);
    }
    if (!html.includes('Không rõ gói') || !html.includes('Gói 1 tháng')) {
      throw new Error(`gói phổ biến mất tên: ${html}`);
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit135 popular plan JS OK');
})();

// Vòng 120: dashboard/báo cáo số âm biến thể không thành hôm nay/
// sắp hết hạn nhẹ, giờ cao điểm trùng gộp và giờ ngoài 0-23 bị loại.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function canonicalRole\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const money = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /const finiteNumber = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
  /function legacyDateText\(value\) \{[\s\S]*?\n\}/,
  /function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/,
  /function checkoutValue\(checkin\) \{[\s\S]*?\n\}/,
  /const asObjectList = [^\n]+/,
  /function localDateText\(d\) \{[\s\S]*?\n\}/,
];
const helpers = () => [
  ...HELPERS.map(grab),
  grabOptional(/const signedInt = [^\n]+/),
].join('\n');
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

(async () => {
  await check('dashboard ngày âm biến thể', async () => {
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
        active_members: 1, total_members: 1, new_members_month: 0,
        inside_now: 0, checkins_today: 0, frozen_members: 0,
        expired_members: 0, revenue_today_vnd: 0,
        revenue_month_vnd: 0, revenue_year_vnd: 0,
        expiring_soon: [{
          id: 2, member_id: 3, member_name: 'Nam', member_code: 'HV3',
          plan_name: '1 tháng', reminder_tier: 'Hết hạn hôm nay',
          days_remaining: '－２', end_date: '2026-12-08',
          bonus_days_applied: 0,
        }],
        inside_list: [], recent_checkins_today: [], popular_plans: [],
        active_promotions: [],
        birthdays: [{
          id: 6, full_name: 'Lan', code: 'HV6', in_days: '－１',
          birthday: '2026-12-09',
        }],
        trials: [], low_stock_products: [],
      };
    }
    eval([helpers(), grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await renderDashboard();
    const html = Object.values(els).map((el) => el.innerHTML).join('\n');
    if (!html.includes('badge expired')) throw new Error(`days_remaining âm không badge expired: ${html}`);
    if (html.includes('Sinh nhật hôm nay')) throw new Error('in_days âm thành sinh nhật hôm nay');
    if (!html.includes('2026-12-09')) throw new Error('sinh nhật âm mất ngày');
  });

  await check('báo cáo giờ cao điểm trùng/sai', () => {
    const state = {
      user: { role: 'admin' },
      report: {
        from: '2026-12-01', to: '2026-12-10', revenue_vnd: 0,
        by_plan: [],
        peak_hours: [
          { hour: '１８', total: '２' },
          { hour: 18, total: 3 },
          { hour: 24, total: 9 },
          { hour: '-１', total: 9 },
        ],
        at_risk: [], expenses: [],
      },
    };
    const ICONS = { wallet: '', bag: '', undo: '', receipt: '', chart: '', userPlus: '', scan: '', activity: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= {
      innerHTML: '', elements: { from: { value: '' }, to: { value: '' } },
    });
    function table() {}
    function memberCell(name) { return name; }
    eval([helpers(), grab(/function renderReports\(\) \{[\s\S]*?\n\}/)].join('\n'));
    renderReports();
    const html = els['#reportPeakHours'].innerHTML;
    if (!html.includes('18:00') || !html.includes('5 lượt')) {
      throw new Error(`giờ cao điểm chưa gộp: ${html}`);
    }
    if (html.includes('24:00') || html.includes('00:00')) {
      throw new Error(`giờ cao điểm ngoài khoảng còn hiện: ${html}`);
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit120 report/dashboard JS OK');
})();

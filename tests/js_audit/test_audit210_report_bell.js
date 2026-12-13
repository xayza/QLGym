// Vòng 210 — báo cáo/dashboard/chuông JS.
// D: by_plan chỉ khác hoa/thường gộp một dòng + nhãn Không rõ gói
//    chuẩn; giờ cao điểm lẻ (9.9) không cắt thành 9; at-risk trùng
//    id biến thể một dòng; chuông trùng hệt đếm một lần (loại khác
//    của cùng người giữ đủ); dashboard trong phòng trùng người và
//    lượt gần đây trùng id biến thể hiện một lần.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('missing ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('missing fn ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6;
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}
const els = {};
function el(sel) {
  return els[sel] || (els[sel] = {
    innerHTML: '', textContent: '',
    classList: { toggle() {}, add() {}, remove() {} },
    elements: { from: { value: 'x' }, to: { value: 'y' } },
  });
}
global.document = { querySelector: el };
const pieces = [
  grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'),
  grab(/const legacyNumber = [^\n]+/), grab(/const money = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/), grab(/const signedInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grabFn('esc'), grab(/const asObjectList = [^\n]+/),
  grabFn('canonicalRole'), grabFn('renderReports'), grabFn('renderBell'),
  grabFn('renderDashboard'),
].join('\n');

(async () => {
  globalThis.__r = {};
  await eval('(async () => {' + pieces + `
    const $ = (s) => document.querySelector(s);
    const ICONS = { users:'', activity:'', scan:'', clock:'', wallet:'',
      trend:'', bag:'', undo:'', receipt:'', chart:'', userPlus:'' };
    const pageMeta = { members:{}, payments:{}, pos:{}, checkins:{}, dashboard:{} };
    const table = (e, h, rows) => { e.innerHTML = rows.join(''); };
    const memberCell = (name) => '<span>' + esc(name) + '</span>';
    const memberCellButton = (name) => '<span>' + esc(name) + '</span>';
    const legacyDateText = (v) => String(v || '');
    const legacyDateTimeText = (v) => String(v || '');
    const localDateText = () => '2026-12-12';
    const checkinSource = () => 'manual';
    const checkoutValue = () => '';
    const isInsideNow = () => true;
    let dashboardSeq = 0;
    let dashboardData = null;
    const api = async () => dashboardData;
    const state = { user: { role: 'admin' }, checkins: [], plans: [],
      report: {
        from: '2026-12-01', to: '2026-12-12', revenue_vnd: 500000,
        pos_revenue_vnd: 0, refunds_vnd: 0, expenses_vnd: 0,
        profit_vnd: 500000, new_members: 0, checkins: 0, inside_now: 0,
        by_plan: [
          { plan_name: 'Goi VIP', invoices: 1, revenue_vnd: 300000 },
          { plan_name: 'GOI VIP', invoices: 1, revenue_vnd: 200000 },
          { plan_name: 'Không rõ gói', invoices: 0, revenue_vnd: 0 },
          { plan_name: 'KHÔNG RÕ GÓI', invoices: 0, revenue_vnd: 0 }],
        peak_hours: [{ hour: 9, total: 2 }, { hour: '９', total: 1 },
          { hour: 9.9, total: 5 }, { hour: -0.5, total: 7 }],
        at_risk: [
          { id: 2, full_name: 'A', code: 'HV2', last_checkin: null },
          { id: '２', full_name: 'A', code: 'HV2', last_checkin: null }],
        expenses: [] },
      notifications: [
        { kind: 'debt', title: 'A còn nợ 100đ', detail: 'Bấm để thu tiền', member_id: 2, page: 'payments' },
        { kind: 'debt', title: 'A còn nợ 100đ', detail: 'Bấm để thu tiền', member_id: '２', page: 'payments' },
        { kind: 'sessions', title: 'A sắp hết buổi tập', detail: 'Còn 1/12 buổi tập', member_id: 2, page: 'members' }] };
    renderReports();
    renderBell();
    globalThis.__r.byPlan = $('#reportByPlan').innerHTML;
    globalThis.__r.peak = $('#reportPeakHours').innerHTML;
    globalThis.__r.atRisk = $('#reportAtRisk').innerHTML;
    globalThis.__r.badge = $('#bellBadge').textContent;
    globalThis.__r.bell = $('#bellPanel').innerHTML;
    const base = { active_members: 1, total_members: 1, new_members_month: 0,
      inside_now: 1, checkins_today: 2, frozen_members: 0,
      expiring_soon: [], expired_members: 0, revenue_today_vnd: 0,
      revenue_month_vnd: 0, revenue_year_vnd: 0, popular_plans: [],
      active_promotions: [], birthdays: [], trials: [],
      low_stock_products: [] };
    dashboardData = { ...base,
      inside_list: [
        { id: 5, member_id: 2, member_name: 'A', plan_name: 'Goi', checkin_at: '2026-12-12 09:00:00' },
        { id: 6, member_id: '２', member_name: 'A', plan_name: 'Goi', checkin_at: '2026-12-12 10:00:00' }],
      recent_checkins_today: [] };
    await renderDashboard();
    globalThis.__r.inside = $('#insideNowList').innerHTML;
    dashboardData = { ...base, inside_list: [],
      recent_checkins_today: [
        { id: 5, member_id: 2, member_name: 'A', plan_name: 'Goi', checkin_at: '2026-12-12 09:00:00' },
        { id: '５', member_id: 2, member_name: 'A', plan_name: 'Goi', checkin_at: '2026-12-12 09:00:00' }] };
    await renderDashboard();
    globalThis.__r.recent = $('#insideNowList').innerHTML;
  })()`);
  const r = globalThis.__r;
  check('D1 by_plan hoa/thường gộp một dòng 500k',
    (r.byPlan.match(/list-item/g) || []).length === 2
      && r.byPlan.includes('2 hóa đơn') && r.byPlan.includes('500.000đ'),
    r.byPlan);
  check('D2 nhãn Không rõ gói chuẩn, không tiền tố Gói',
    r.byPlan.includes('<strong>Không rõ gói</strong>')
      && !r.byPlan.includes('Gói KHÔNG'), r.byPlan);
  check('D3 giờ cao điểm lẻ bị loại, giờ toàn giác gộp',
    r.peak.includes('09:00') && r.peak.includes('3 lượt')
      && !r.peak.includes('00:00'), r.peak);
  check('D4 at-risk trùng id biến thể một dòng',
    (r.atRisk.match(/list-item/g) || []).length === 1, r.atRisk);
  check('D5 chuông trùng hệt đếm một lần, loại khác giữ đủ',
    r.badge === 2 && (r.bell.match(/bell-item/g) || []).length === 2,
    r.badge + ' ' + r.bell);
  check('D6 dashboard trong phòng trùng người một dòng',
    (r.inside.match(/list-item/g) || []).length === 1, r.inside);
  check('D7 lượt gần đây trùng id biến thể một dòng',
    (r.recent.match(/list-item/g) || []).length === 1, r.recent);
  if (failures) process.exit(1);
  console.log('OK test_audit210_report_bell');
})();

// Vòng 90: mặt lạ mã vô hình/mồ côi ở danh sách chờ gắn; dashboard,
// báo cáo, chuông không vỡ khi mảng/dòng dữ liệu sai dạng.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'signedInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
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
  await check('dedupeUnknownFaces bỏ mã vô hình, giữ mặt mồ côi', () => {
    eval([grab(/const asObjectList = [^\n]+/), grab(/function dedupeUnknownFaces[\s\S]*?\n\}/)].join('\n'));
    const rows = dedupeUnknownFaces([
      { result: 'rejected', member_id: null, external_member_id: '\u200b\u200b' },
      { result: 'rejected', member_id: 99999, member_exists: false, external_member_id: 'FACE-ORPHAN' },
      { result: 'rejected', member_id: 7, member_exists: true, external_member_id: 'FACE-KNOWN' },
      { result: 'rejected', member_id: null, external_member_id: 'FACE1' },
    ]);
    const codes = rows.map((x) => x.external_member_id);
    if (JSON.stringify(codes) !== JSON.stringify(['FACE-ORPHAN', 'FACE1'])) {
      throw new Error(`kết quả sai: ${JSON.stringify(codes)}`);
    }
  });

  await check('chuông không vỡ dữ liệu sai dạng', () => {
    const state = { notifications: [null, { title: 'Nợ', detail: 'Bấm', member_id: 1, page: 'payments' }] };
    const pageMeta = { payments: [], dashboard: [] };
    const els = {
      '#bellBadge': { textContent: '', classList: { toggle() {} } },
      '#bellPanel': { innerHTML: '' },
    };
    global.$ = (sel) => els[sel];
    eval([grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const asObjectList = [^\n]+/), grab(/function renderBell\(\) \{[\s\S]*?\n\}/)].join('\n'));
    renderBell();
    if (String(els['#bellBadge'].textContent) !== '1') {
      throw new Error(`badge sai: ${els['#bellBadge'].textContent}`);
    }
    state.notifications = { length: 3 };
    renderBell();
    if (String(els['#bellBadge'].textContent) !== '0') {
      throw new Error('notifications không phải mảng vẫn hiện badge');
    }
  });

  await check('báo cáo không vỡ mảng/dòng sai dạng', () => {
    const state = {
      user: { role: 'admin' },
      report: {
        from: '2026-12-01', to: '2026-12-09',
        by_plan: [null, { plan_name: '1 tháng', invoices: 1, revenue_vnd: 300000 }],
        peak_hours: [null, { hour: 18, total: 2 }],
        at_risk: [null],
        expenses: {},
      },
    };
    const ICONS = { wallet: '', bag: '', undo: '', receipt: '', chart: '', userPlus: '', scan: '', activity: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '', elements: { from: { value: '' }, to: { value: '' } } });
    function table() {}
    function memberCell(name) { return esc(name); }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/), grab(/const signedInt = [^\n]+/), grab(/const asObjectList = [^\n]+/),
      grab(/function renderReports\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderReports();
    if (!els['#reportByPlan'].innerHTML.includes('1 tháng')) {
      throw new Error('báo cáo mất dòng gói hợp lệ');
    }
  });

  await check('dashboard không vỡ mảng/dòng sai dạng', async () => {
    const state = { user: { role: 'admin' }, plans: [], checkins: [] };
    const ICONS = { users: '', activity: '', scan: '', clock: '', wallet: '', trend: '', tag: '', box: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '' });
    let dashboardSeq = 0;
    async function api() {
      return {
        expiring_soon: [null],
        inside_list: {},
        recent_checkins_today: {},
        popular_plans: [null, { id: 1, name: '1 tháng', total: 2 }],
        active_promotions: {},
        birthdays: null,
        trials: {},
        low_stock_products: [null],
      };
    }
    function memberCellButton(name) { return esc(name); }
    function promotionBenefit() { return 'Giảm 10%'; }
    function localDateText() { return '2026-12-09'; }
    function isInsideNow() { return false; }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/), grab(/const signedInt = [^\n]+/), grab(/const asObjectList = [^\n]+/),
      grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await renderDashboard();
    if (!els['#popularPlansList'].innerHTML.includes('1 tháng')) {
      throw new Error('dashboard mất gói phổ biến hợp lệ');
    }
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit90 JS OK');
})();

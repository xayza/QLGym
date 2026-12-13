// Vòng 105: số/tên đời cũ toàn giác/vô hình ở dashboard/báo cáo/chuông
// hiện đúng thay vì 0/dòng trống; nguồn quét mặt toàn giác ra nhãn đúng.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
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
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  await check('money/nonnegativeInt toàn giác', () => {
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const money = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/), grab(/const signedInt = [^\n]+/),
      'globalThis.__money = money; globalThis.__nonnegativeInt = nonnegativeInt;',
    ].join('\n'));
    const money = globalThis.__money; const nonnegativeInt = globalThis.__nonnegativeInt;
    if (!money('３０００００').includes('300.000')) throw new Error(`money: ${money('３０００００')}`);
    if (nonnegativeInt('１８') !== 18) throw new Error(`nonnegativeInt: ${nonnegativeInt('１８')}`);
    if (!money('－１５００').includes('1.500')) throw new Error(`money âm: ${money('－１５００')}`);
  });

  await check('memberCell tên/mã vô hình toàn giác', () => {
    const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
    function initials(name) { return String(name || '?').slice(0, 1); }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function avatarHtml[\s\S]*?\n\}/),
      grab(/function memberCell\(name[\s\S]*?\n\}/),
    ].join('\n'));
    const html = memberCell('Ａｎ\u200b', 'ＨＶ１', '', '１ tháng');
    if (!html.includes('An') || !html.includes('HV1')) throw new Error(`memberCell: ${html}`);
    const blank = memberCell('\u200b', '', '');
    if (!blank.includes('Hội viên không tên')) throw new Error(`memberCell trống: ${blank}`);
  });

  await check('chuông tiêu đề vô hình/toàn giác', () => {
    const state = { notifications: [{ title: 'Ａｎ\u200b còn nợ', detail: '\u200bBấm để thu', member_id: 1, page: 'payments' }] };
    const pageMeta = { payments: [], dashboard: [] };
    const els = { '#bellBadge': { textContent: '', classList: { toggle() {} } }, '#bellPanel': { innerHTML: '' } };
    global.$ = (sel) => els[sel];
    const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/const asObjectList = [^\n]+/),
      grab(/function renderBell\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderBell();
    if (!els['#bellPanel'].innerHTML.includes('An còn nợ')) throw new Error(els['#bellPanel'].innerHTML);
    if (els['#bellPanel'].innerHTML.includes('\u200b')) throw new Error('còn zero-width trong chuông');
  });

  await check('báo cáo tên gói vô hình không tiền tố Gói', () => {
    const state = {
      user: { role: 'admin' },
      report: {
        from: '2026-12-01', to: '2026-12-09', revenue_vnd: '３０００００',
        by_plan: [{ plan_name: 'Không rõ gói\u200b', invoices: '１', revenue_vnd: '３０００００' }],
        peak_hours: [{ hour: '１８', total: '２' }],
        at_risk: [], expenses: [],
      },
    };
    const ICONS = { wallet: '', bag: '', undo: '', receipt: '', chart: '', userPlus: '', scan: '', activity: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '', elements: { from: { value: '' }, to: { value: '' } } });
    function table() {}
    function memberCell(name) { return name; }
    const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const money = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/), grab(/const signedInt = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/function renderReports\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderReports();
    const html = els['#reportByPlan'].innerHTML;
    if (html.includes('Gói Không rõ gói')) throw new Error(`tiền tố thừa: ${html}`);
    if (!html.includes('300.000')) throw new Error(`doanh thu toàn giác: ${html}`);
    if (!els['#reportPeakHours'].innerHTML.includes('18:00')) throw new Error(els['#reportPeakHours'].innerHTML);
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit105 report/bell JS OK');
})();

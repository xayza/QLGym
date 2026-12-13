// Vòng 106: badge VietQR configured toàn giác, tên file CSV kind lạ,
// kết quả tìm kiếm toàn app id toàn giác vẫn mở đúng hồ sơ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'vietqrAccountText', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

check('badge VietQR configured toàn giác', () => {
  const els = {
    '#vietqrBank': { value: '', dataset: {} },
    '#vietqrAccount': { value: '', dataset: {} },
    '#vietqrName': { value: '', dataset: {} },
    '#vietqrSepay': { value: '', dataset: {} },
    '#vietqrConfigBadge': { textContent: '', className: '' },
  };
  global.$ = (sel) => els[sel] || null;
  const state = { vietqrSettings: { bank: 'MB', account: '123456', account_name: 'A', configured: 'ｔｒｕｅ', version: '２' }, vietqr: null };
  eval([
    grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
    grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/),
  ].join('\n'));
  fillVietqrForm();
  if (!els['#vietqrConfigBadge'].textContent.includes('MB')) {
    throw new Error('badge báo chưa cấu hình: ' + els['#vietqrConfigBadge'].textContent);
  }
});

check('tìm kiếm toàn app id toàn giác', () => {
  let globalSearchResults = [{ id: '７', full_name: 'Đức', code: 'HV7', phone: '0901' }];
  let globalSearchQuery = 'duc';
  const box = { innerHTML: '', classList: { add() {}, remove() {} } };
  global.$ = () => box;
  function memberCell(name) { return esc(name); }
  eval([
    grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const asObjectList = [^\n]+/),
    grab(/function renderGlobalSearchResults\(\) \{[\s\S]*?\n\}/),
  ].join('\n'));
  renderGlobalSearchResults();
  if (!box.innerHTML.includes('selectGlobalSearchMember(7)')) {
    throw new Error('id toàn giác thành 0: ' + box.innerHTML);
  }
});

check('exportCsv tên file kind an toàn', () => {
  const exportCsv = grab(/async function exportCsv[\s\S]*?\n\}/);
  if (!/replace\(\/\[\^a-z0-9\]\/g/.test(exportCsv)) {
    throw new Error('tên file CSV chưa lọc kind lạ');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit106 JS OK');

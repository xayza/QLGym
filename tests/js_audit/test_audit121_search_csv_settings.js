// Vòng 121: form VietQR tài khoản 123456.0 hiện đúng số, form DAHAHI
// poll 1.000/enabled 2, exportCsv kind toàn giác gửi đúng loại.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'vietqrAccountText', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList', 'signedInt']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('form VietQR tài khoản số thực', () => {
  const els = {
    '#vietqrBank': { value: '', dataset: {} },
    '#vietqrAccount': { value: '', dataset: {} },
    '#vietqrName': { value: '', dataset: {} },
    '#vietqrSepay': { value: '', dataset: {} },
    '#vietqrConfigBadge': { textContent: '', className: '' },
  };
  global.$ = (sel) => els[sel] || null;
  const state = { vietqrSettings: { bank: 'MB', account: '123456.0', account_name: 'A', configured: true, version: 2 }, vietqr: null };
  eval(grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/));
  fillVietqrForm();
  if (els['#vietqrAccount'].value !== '123456') throw new Error('tài khoản hiện ' + els['#vietqrAccount'].value);
  if (!els['#vietqrConfigBadge'].textContent.includes('123456')) throw new Error('badge ' + els['#vietqrConfigBadge'].textContent);
  if (els['#vietqrConfigBadge'].textContent.includes('123456.0')) throw new Error('badge còn .0');
});

check('form DAHAHI poll nghìn enabled 2', () => {
  const form = {
    dataset: {},
    elements: {
      domain: { value: '' }, api_url: { value: '' }, app_key: { value: '' },
      secret_key: { value: '', placeholder: '' }, device_code: { value: '' },
      poll_minutes: { value: '' }, enabled: { checked: false },
    },
  };
  const els = { '#deviceInfo': { textContent: '' }, '#dahahiForm': form, '#dahahiStatus': { textContent: '' }, '#simulateMember': null, '#unknownFaces': null, '#unknownFaceCard': null };
  global.$ = (sel) => els[sel] || null;
  const state = {
    deviceInfo: null, members: [], faceEvents: [],
    dahahiSettings: { domain: 'https://scanner.local', api_url: '', app_key: '', secret_set: false, device_code: '', poll_minutes: '1.000', enabled: '2', version: 3, last_status: '', last_sync_at: '' },
  };
  function memberOptions() { return ''; }
  function dedupeUnknownFaces() { return []; }
  eval(grab(/function renderKiosk\(\) \{[\s\S]*?\n\}/));
  renderKiosk();
  if (String(form.elements.poll_minutes.value) !== '1000') throw new Error('poll ' + form.elements.poll_minutes.value);
  if (!form.elements.enabled.checked) throw new Error('enabled 2 thành tắt');
});

check('exportCsv kind toàn giác', () => {
  const body = grab(/async function exportCsv[\s\S]*?\n\}/);
  if (!/cleanLegacyKey\(kind\)/.test(body)) throw new Error('kind chưa NFKC: ' + body.slice(0, 200));
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit121 JS OK');

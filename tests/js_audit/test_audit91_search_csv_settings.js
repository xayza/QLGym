// Vòng 91: đăng xuất xóa badge/version cài đặt phiên cũ; tìm kiếm toàn
// app không vỡ dữ liệu sai dạng; xuất CSV mã hóa kind trong URL.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

check('logout xóa badge và version cài đặt', () => {
  const logout = grab(/function logout\(\) \{[\s\S]*?\n\}/);
  if (!logout.includes('#vietqrConfigBadge')) {
    throw new Error('logout chưa xóa badge VietQR của phiên cũ');
  }
  if (!logout.includes('delete dahahiForm.dataset.version')
      || !logout.includes('delete el.dataset.version')) {
    throw new Error('logout chưa xóa version form cài đặt của phiên cũ');
  }
});

check('tìm kiếm toàn app bỏ dòng sai dạng', () => {
  let globalSearchResults = [null, { id: 7, full_name: 'Đức', code: 'HV7', phone: '0901' }];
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
  if (!box.innerHTML.includes('Đức')) throw new Error('mất kết quả hợp lệ');
});

check('global search và exportCsv xử lý dữ liệu/URL an toàn', () => {
  if (!src.includes('asObjectList(await api(`/api/members?q=${encodeURIComponent(query)}`)).slice(0, 8)')) {
    throw new Error('kết quả global search chưa ép về danh sách object');
  }
  const exportCsv = grab(/async function exportCsv[\s\S]*?\n\}/);
  if (!exportCsv.includes('encodeURIComponent(exportKind)')) {
    throw new Error('exportCsv chưa mã hóa kind');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit91 JS OK');

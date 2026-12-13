// Vòng 136: tìm kiếm toàn app Enter/bấm kết quả id biến thể mở đúng
// người, kết quả id rác không mở hồ sơ 0; exportCsv kind thừa khoảng
// trắng/gạch gửi đúng loại.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('global search id biến thể và id rác', () => {
  const box = { innerHTML: '', classList: { add() {}, remove() {} } };
  const input = { value: 'an' };
  global.$ = (sel) => sel === '#globalSearchResults' ? box : input;
  global.esc = (v) => String(v ?? '');
  global.memberCell = (name) => String(name || '');
  let globalSearchResults = [
    { id: 'rác', full_name: 'Rác' },
    { id: '２', full_name: 'An' },
  ];
  let globalSearchQuery = 'an';
  let globalSearchResultsQuery = 'an';
  let globalSearchSeq = 0;
  const opened = [];
  function openMemberDetail(id) { opened.push(id); }
  eval(grab(/function renderGlobalSearchResults\(\) \{[\s\S]*?\n\}/));
  eval(grab(/function selectGlobalSearchMember\(memberId\) \{[\s\S]*?\n\}/));
  renderGlobalSearchResults();
  if (box.innerHTML.includes('selectGlobalSearchMember(0)')) {
    throw new Error('kết quả id rác vẫn bấm mở hồ sơ 0: ' + box.innerHTML);
  }
  if (!box.innerHTML.includes('selectGlobalSearchMember(2)')) {
    throw new Error('id toàn giác không thành 2: ' + box.innerHTML);
  }
  // Enter chọn kết quả đầu còn dùng được, id đã chuẩn hóa.
  const keydown = grab(/\$\('#globalSearch'\)\.addEventListener\('keydown'[\s\S]*?\n\}\);/);
  if (!/nonnegativeInt|legacyId/.test(keydown)) {
    throw new Error('Enter gửi id nguyên văn: ' + keydown);
  }
  selectGlobalSearchMember('２');
  selectGlobalSearchMember('rác');
  if (JSON.stringify(opened) !== '[2]') {
    throw new Error('mở hồ sơ sai: ' + JSON.stringify(opened));
  }
});

check('exportCsv kind thừa khoảng trắng', () => {
  const body = grab(/async function exportCsv[\s\S]*?\n\}/);
  if (!/cleanLegacyKey\(kind\)/.test(body)) throw new Error('kind chưa làm sạch');
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit136 JS OK');

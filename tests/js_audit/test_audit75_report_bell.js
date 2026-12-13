// Vòng 75: mặt lạ mã toàn khoảng trắng không hiện dòng trống trong
// danh sách chờ gắn; doanh thu theo gói "Không rõ gói" không bị
// tiền tố thành "Gói Không rõ gói".
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('dedupeUnknownFaces bỏ mã toàn khoảng trắng', () => {
  const match = src.match(/function dedupeUnknownFaces[\s\S]*?\n\}/);
  if (!match) throw new Error('không tìm thấy dedupeUnknownFaces');
  eval([src.match(/const asObjectList = [^\n]+/)[0], match[0]].join('\n'));
  const rows = dedupeUnknownFaces([
    { result: 'rejected', member_id: null, external_member_id: '   ' },
    { result: 'rejected', member_id: null, external_member_id: 'FACE1' },
    { result: 'rejected', member_id: null, external_member_id: ' face1 ' },
  ]);
  if (rows.length !== 1 || rows[0].external_member_id !== 'FACE1') {
    throw new Error(`kết quả sai: ${JSON.stringify(rows)}`);
  }
});

check('by_plan Không rõ gói không thêm tiền tố Gói', () => {
  const line = src.split('\n').find((l) => l.includes("$('#reportByPlan')"));
  if (!line) throw new Error('không tìm thấy dòng reportByPlan');
  if (!line.includes("planName === 'Không rõ gói'")) {
    throw new Error('vẫn tiền tố Gói cho mọi tên gói');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit75 JS OK');

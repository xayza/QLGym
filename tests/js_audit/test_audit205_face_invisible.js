// Vòng 205: mã mặt/trạng thái chèn dấu vô hình Cf/Mn (soft hyphen,
// variation selector, grapheme joiner) phía JS phải khớp server:
// faceCodeKey gộp cùng một mặt lạ, placeholder biến thể không hiện
// chờ gắn/tự gắn, result/source/checkout_at biến thể đọc đúng.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); }
  catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
function assert(cond, msg) { if (!cond) throw new Error(msg || 'sai'); }
function loadFn(name) {
  const m = src.match(new RegExp('function ' + name + '\\([^\\n]*\\}'))
    || src.match(new RegExp('function ' + name + '\\([\\s\\S]*?\\n\\}'));
  if (!m) throw new Error('khong tim thay ham ' + name);
  global[name] = eval('(' + m[0] + ')');
}
global.nonnegativeInt = (v) => { const n = Number(v || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
global.asObjectList = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []);
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey',
  'isPlaceholderFaceCode', 'faceResult', 'checkinSource', 'checkoutValue',
  'legacyDateTimeText', 'legacyId', 'faceMemberExists', 'findMemberByFaceCode',
  'isKnownFaceCode', 'dedupeUnknownFaces']) loadFn(n);
global.state = { members: [] };

check('J1 faceCodeKey bo dau vo hinh Cf/Mn', () => {
  assert(faceCodeKey('FACE\u00ad77') === faceCodeKey('FACE77'), 'soft hyphen');
  assert(faceCodeKey('FACE\ufe0f77') === faceCodeKey('FACE77'), 'variation selector');
  assert(faceCodeKey('FACE\u034f77') === faceCodeKey('FACE77'), 'grapheme joiner');
  assert(faceCodeText('FACE\u00ad77') === 'FACE77', 'faceCodeText gui di sach');
});
check('J2 placeholder bien the vo hinh', () => {
  assert(isPlaceholderFaceCode('unk\u00adnown') === true, 'soft hyphen');
  assert(isPlaceholderFaceCode('unknown\ufe0f') === true, 'variation selector');
  assert(isPlaceholderFaceCode('FACE77') === false, 'ma that');
});
check('J3 result/source/checkout bien the vo hinh', () => {
  assert(faceResult({ result: 'check\ufe0fin' }) === 'checkin', 'result VS');
  assert(faceResult({ result: 'check\u00adin' }) === 'checkin', 'result soft');
  assert(checkinSource({ source: 'face\ufe0f' }) === 'face', 'source VS');
  assert(checkoutValue({ checkout_at: '\ufe0f' }) === '', 'checkout VS only');
  assert(checkoutValue({ checkout_at: 'false\ufe0f' }) === '', 'checkout false VS');
});
check('J4 dedupe mat la bien the vo hinh mot dong', () => {
  const rows = dedupeUnknownFaces([
    { id: 3, result: 'rejected', external_member_id: 'FACE77' },
    { id: 2, result: 'rejected', external_member_id: 'FACE\u00ad77' },
    { id: 1, result: 'rejected', external_member_id: 'FACE\ufe0f77' },
  ]);
  assert(rows.length === 1, 'rows=' + rows.length);
});
check('J5 ma da thuoc hoi vien bien the vo hinh la ma quen', () => {
  global.state = { members: [{ id: 1, code: 'HV0001', face_external_id: 'FACE77', phone: '0900000001' }] };
  assert(isKnownFaceCode('FACE\u00ad77') === true, 'soft hyphen known');
  assert(isKnownFaceCode('FACE\ufe0f77') === true, 'VS known');
  global.state = { members: [] };
});
if (failures.length) { console.error('FAILURES: ' + failures.join('; ')); process.exit(1); }
console.log('OK audit205 face invisible');

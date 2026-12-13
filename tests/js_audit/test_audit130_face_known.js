// Vòng 130: lượt rejected mồ côi nhưng mã đã thuộc hội viên thật
// (mã HV/mã mặt/SĐT dạng +84/0084/thiếu 0, toàn giác/hoa thường)
// không phải mặt lạ chờ gắn; latestUnknownFace không lấy mã đã biết
// gắn cho hội viên mới.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.join(__dirname, '..', '..', 'app', 'static', 'app.js'), 'utf8');

function grab(name) {
  const re = new RegExp(`function ${name}\\s*\\([\\s\\S]*?\\n\\}\\n`);
  const m = src.match(re);
  if (!m) throw new Error(`missing function ${name}`);
  return m[0];
}
function grabOpt(name) {
  try { return grab(name); } catch (e) { return ''; }
}
function grabConst(name) {
  const m = src.match(new RegExp(`const ${name} = .*;`));
  if (!m) throw new Error(`missing const ${name}`);
  return m[0];
}

const fullwidth = s => s.replace(/[!-~]/g,
  c => String.fromCharCode(c.charCodeAt(0) + 0xFEE0));

global.state = {
  members: [{
    id: 1, code: 'HV0001', phone: '0900013001',
    face_external_id: 'FACE130', face_code: 'FACE130',
  }],
  faceEvents: [],
};

const code = [
  grab('cleanLegacyText'), grab('cleanLegacyKey'), grab('faceCodeText'), grab('faceCodeKey'), grab('memberStatusValue'), grab('canonicalRole'), grab('legacyBool'),
  grabConst('legacyNumber'), grabConst('nonnegativeInt'),
  grab('legacyId'), grab('legacyDateText'), grab('legacyDateTimeText'),
  grab('faceResult'), grab('faceMemberExists'),
  grabConst('asObjectList'),
  grabOpt('findMemberByFaceCode'), grabOpt('isKnownFaceCode'),
  grab('dedupeUnknownFaces'), grab('latestUnknownFace'),
].join('\n');
eval(code + `
;global.__fns = { dedupeUnknownFaces, latestUnknownFace,
  isKnownFaceCode: typeof isKnownFaceCode === 'function'
    ? isKnownFaceCode : null };`);
const f = global.__fns;

let failed = 0;
function check(name, cond) {
  if (!cond) { console.log('FAIL', name); failed += 1; }
}

const nowText = new Date().toISOString().slice(0, 19).replace('T', ' ');
const orphan = (id, codeValue) => ({
  id, member_id: null, member_exists: false, result: 'rejected',
  external_member_id: codeValue, occurred_at: nowText,
});

for (const known of [
  'HV0001', 'hv0001', fullwidth('HV0001'), ' FACE130 ', 'face130',
  '0900013001', '+84900013001', '0084900013001', '900013001',
]) {
  check(`known code ${known}`,
    !!f.isKnownFaceCode && f.isKnownFaceCode(known) === true);
  check(`dedupe excludes ${known}`,
    f.dedupeUnknownFaces([orphan(10, known)]).length === 0);
}
check('unknown code kept',
  f.dedupeUnknownFaces([orphan(11, 'FACE130UNKNOWN')]).length === 1);
check('unknown not known',
  !!f.isKnownFaceCode && f.isKnownFaceCode('FACE130UNKNOWN') === false);

global.state.faceEvents = [
  orphan(20, 'HV0001'),
  orphan(21, 'FACE130UNKNOWN'),
];
const latest = f.latestUnknownFace();
check('latest unknown skips known code',
  !!latest && latest.external_member_id === 'FACE130UNKNOWN');

if (failed) { console.log(failed + ' failed'); process.exit(1); }
console.log('audit130 face known OK');

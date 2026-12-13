// Vòng 200 — avatar BMP/charset/khoảng trắng, /faces/ tên lạ không bị
// form sửa xóa; mặt lạ mã placeholder không hiện chờ gắn/tự gắn.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'cleanLegacyNote', 'faceCodeText',
  'faceCodeKey', 'isPlaceholderFaceCode', 'safeAvatarPath', 'faceEventImage',
  'legacyBool', 'legacyId', 'esc', 'initials', 'avatarHtml',
  'legacyDateText', 'planOptions', 'memberForm', 'dedupeUnknownFaces',
  'latestUnknownFace', 'faceResult', 'faceMemberExists', 'legacyDateTimeText',
  'findMemberByFaceCode', 'isKnownFaceCode']
  .map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
const state = { members: [], faceEvents: [], consumedFaceEvents: new Set() };
const nonnegativeInt = (value) => { const n = Number(value); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const asObjectList = (value) => (Array.isArray(value) ? value.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : []);

const bmp = 'data:image/bmp;base64,Qk14eHh4';
const pngCharset = 'data:image/png;charset=utf-8;base64,iVBORw0KGgo=';
const pngSpaced = 'data:image/png;base64,iVBORw0K Ggo=';
for (const value of [bmp, pngCharset, pngSpaced, '/faces/-face.jpg',
  '/faces/.hidden.jpg', '/faces/face%20a.jpg', '/faces/face+a.jpg']) {
  check('safe ' + value.slice(0, 32), safeAvatarPath(value), value);
  check('event ' + value.slice(0, 32), faceEventImage({ image_url: value }), value);
}
for (const value of ['data:image/svg+xml;base64,PHN2Zz4=', '/faces/../x.jpg',
  '/faces/%2e%2e%2fx.jpg', 'javascript:alert(1)']) {
  check('reject ' + value.slice(0, 32), safeAvatarPath(value), '');
}
const form = memberForm({ id: 1, full_name: 'A', phone: '0900002001', avatar_path: '/faces/-face.jpg' });
check('form keeps avatar', form.includes('value="/faces/-face.jpg"'), true);
const formBmp = memberForm({ id: 1, full_name: 'A', phone: '0900002001', avatar_path: bmp });
check('form keeps bmp', formBmp.includes(`value="${bmp}"`), true);

check('placeholder unknown', isPlaceholderFaceCode('unknown'), true);
check('placeholder na dots', isPlaceholderFaceCode('N.A.'), true);
check('placeholder zeros', isPlaceholderFaceCode('0-0'), true);
check('real code', isPlaceholderFaceCode('FACE-200'), false);
const now = new Date().toISOString();
state.faceEvents = [
  { id: 3, external_member_id: 'unknown', result: 'rejected', occurred_at: now },
  { id: 2, external_member_id: 'FACE-REAL200', result: 'rejected', occurred_at: now },
  { id: 1, external_member_id: 'N/A', result: 'rejected', occurred_at: now },
];
check('dedupe skips placeholder', dedupeUnknownFaces(state.faceEvents).map((e) => e.id).join(','), '2');
check('latest skips placeholder', latestUnknownFace()?.external_member_id, 'FACE-REAL200');

if (failed) process.exit(1);
console.log('audit200 member avatar placeholder OK');

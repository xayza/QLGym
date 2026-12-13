// Vòng 220: poll tự gắn mặt lạ không loại mã placeholder
// (unknown/n-a/0000) như dedupeUnknownFaces/latestUnknownFace:
// mã placeholder đi cùng mặt lạ thật làm thành 2 mã nên không tự
// gắn, hoặc tự gắn placeholder bị server từ chối. Source nhãn
// tiếng Việt phía JS khớp server (quét mặt/tại quầy...).
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); }
  catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
async function checkAsync(name, fn) {
  try { await fn(); console.log('PASS ' + name); }
  catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('khong tim thay: ' + re); return m[0]; }
function assert(cond, msg) { if (!cond) throw new Error(msg || 'sai'); }
function loadFn(name) {
  const m = src.match(new RegExp('function ' + name + '\\([^\\n]*\\}'))
    || src.match(new RegExp('function ' + name + '\\([\\s\\S]*?\\n\\}'));
  if (!m) throw new Error('khong tim thay ham ' + name);
  global[name] = eval('(' + m[0] + ')');
}
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey',
  'isPlaceholderFaceCode', 'legacyId', 'faceResult', 'faceMemberExists',
  'checkinSource', 'findMemberByFaceCode', 'isKnownFaceCode']) loadFn(n);
global.nonnegativeInt = (v) => { const n = Number(v || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
global.asObjectList = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []);
global.$ = () => null;
eval(grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/));
eval(grab(/function showScanToast\(event[\s\S]*?\n\}/));
eval('async ' + grab(/function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/));

check('J1 source nhan tieng Viet', () => {
  assert(checkinSource({ source: 'quét mặt' }) === 'face', 'quet mat');
  assert(checkinSource({ source: 'face-checkin' }) === 'face', 'face-checkin');
  assert(checkinSource({ source: 'tại quầy' }) === 'manual', 'tai quay');
  assert(checkinSource({ source: 'thủ công' }) === 'manual', 'thu cong');
  assert(checkinSource({ source: 'manual-checkin' }) === 'manual', 'manual-checkin');
  assert(checkinSource({ source: 'camera' }) === 'camera', 'guard');
});

let apiCalls = [];
global.toast = () => {};
global.closeModal = () => {};
global.loadAll = async () => {};
global.api = async (endpoint, opts) => {
  apiCalls.push({ endpoint, opts });
  if (opts && opts.method === 'POST') return {};
  return global.__freshEvents || [];
};
function setupPoll(fresh) {
  apiCalls = [];
  global.state = {
    token: 't', lastFaceEventId: 100, pendingFaceMemberId: 7,
    pendingFaceModalSeq: null, modalSeq: 1, members: [],
    faceEvents: [], scanToastQueue: [], scanToastShowing: false,
    consumedFaceEvents: new Set(),
  };
  global.__freshEvents = fresh;
}
function ev(id, code, result) {
  return { id, external_member_id: code, member_id: null, result: result || 'rejected', occurred_at: '2026-12-12 10:00:00' };
}
function faceCodePosts() {
  return apiCalls.filter((c) => c.opts && String(c.endpoint).includes('/face-code'));
}

(async () => {
  await checkAsync('J2 placeholder + mat la that -> gan ma that', async () => {
    setupPoll([ev(101, 'unknown'), ev(102, 'FACE-Q')]);
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 1, 'so lan gan=' + faceCodePosts().length);
    assert(String(faceCodePosts()[0].opts.body).includes('FACE-Q'), 'gan sai ma');
  });
  await checkAsync('J3 chi placeholder -> khong tu gan', async () => {
    setupPoll([ev(101, 'unknown')]);
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 0, 'gan placeholder');
    assert(global.state.pendingFaceMemberId === 7, 'mat trang thai cho');
  });
  await checkAsync('J4 luot khong rejected ma la -> khong tu gan', async () => {
    setupPoll([ev(101, 'FACE-Q', 'checkin')]);
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 0, 'gan luot checkin mo coi');
  });
  if (failures.length) { console.error('FAILURES: ' + failures.join('; ')); process.exit(1); }
  console.log('OK audit220 face poll');
})();

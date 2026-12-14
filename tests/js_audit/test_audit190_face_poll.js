// Vòng 190: poll mặt lạ tự gắn (J3) + faceCodeKey; camera máy tính đã gỡ 2026-12-14.
// J3 — pollFaceEventsOnce so mã lạ bằng faceCodeText (phân biệt hoa/
// thường): cùng một mặt lạ quét 2 lần khác hoa thường trong một đợt
// poll thì có 2 "mã" nên không tự gắn cho hội viên đang chờ — nay so
// bằng faceCodeKey, gắn đúng 1 lần.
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
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'legacyId', 'faceResult', 'faceMemberExists', 'checkoutValue', 'checkinSource', 'legacyDateTimeText', 'findMemberByFaceCode', 'isKnownFaceCode']) {
  loadFn(n);
}
global.nonnegativeInt = (v) => { const n = Number(v || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
global.asObjectList = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []);
global.$ = () => null;
global.document = { createElement: () => null };
eval(grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/));
eval(grab(/function showScanToast\(event[\s\S]*?\n\}/));
eval('async ' + grab(/function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/));

check('J1 faceCodeKey hoa/thuong/khoang trang/toan giac/zero-width bang nhau', () => {
  assert(faceCodeKey(' HV0001 ') === faceCodeKey('hv0001'), 'hoa/thuong/khoang trang');
  assert(faceCodeKey('ＨＶ0001') === faceCodeKey('HV0001'), 'toan giac');
  assert(faceCodeKey('FACE-1​') === faceCodeKey('FACE-1'), 'zero-width');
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
function setupPoll({ pendingId, fresh, members }) {
  apiCalls = [];
  global.state = {
    token: 't', lastFaceEventId: 100, pendingFaceMemberId: pendingId || null,
    pendingFaceModalSeq: null, modalSeq: 1, members: members || [],
    faceEvents: [], scanToastQueue: [], scanToastShowing: false,
    consumedFaceEvents: new Set(),
  };
  global.__freshEvents = fresh;
}
function ev(id, code, memberId, result) {
  return { id, external_member_id: code, member_id: memberId || null, result: result || 'rejected', occurred_at: '2026-12-12 10:00:00' };
}
function faceCodePosts() {
  return apiCalls.filter((c) => c.opts && String(c.endpoint).includes('/face-code'));
}

(async () => {
  await checkAsync('J2 poll 2 mat la khac ma -> khong tu gan', async () => {
    setupPoll({ pendingId: 7, fresh: [ev(101, 'FACE-A'), ev(102, 'FACE-B')] });
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 0, 'gan nham: ' + JSON.stringify(apiCalls));
    assert(global.state.pendingFaceMemberId === 7, 'mat trang thai cho');
  });
  await checkAsync('J3 poll 2 mat la cung ma khac hoa -> tu gan dung 1 lan', async () => {
    setupPoll({ pendingId: 7, fresh: [ev(101, 'FACE-A'), ev(102, 'face-a')] });
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 1, 'so lan gan=' + faceCodePosts().length);
    assert(global.state.pendingFaceMemberId === null, 'chua xoa trang thai cho');
  });
  await checkAsync('J4 poll co luot nhan dien dung cua nguoi cho + mat la khac -> khong gan la', async () => {
    setupPoll({ pendingId: 7, fresh: [ev(101, 'FACE-Z', 7, 'checkin'), ev(102, 'FACE-Q')] });
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 0, 'gan de ma dung');
  });
  await checkAsync('J5 poll mat la da thuoc hoi vien -> khong tinh la mat la', async () => {
    setupPoll({ pendingId: 7, fresh: [ev(101, 'HV0001')], members: [{ id: 1, code: 'HV0001', phone: '0900000001' }] });
    await pollFaceEventsOnce();
    assert(faceCodePosts().length === 0, 'gan ma cua nguoi khac');
  });

  check('J6 khong con camera may tinh', () => {
    assert(!src.includes('getUserMedia') && !src.includes('frameQuality'),
      'camera con sot');
  });

  if (failures.length) { console.log('FAILURES: ' + failures.length); process.exit(1); }
  console.log('DONE');
})();

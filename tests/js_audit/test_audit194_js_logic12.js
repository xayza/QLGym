// Vòng 194 — logic giao diện JS sâu lần mười hai.
// QR1: nợ TĂNG trong lúc chờ QR (300k -> 350k, hóa đơn có trong state)
//   thì tạo lại QR theo nợ mới (nợ đổi cả hai chiều, không chỉ giảm).
// QR2: hóa đơn vắng trong state (lastQrDebt rơi về số tiền QR) thì nợ
//   tăng KHÔNG tạo lại (khóa vòng 179: QR thu một phần 100k không bị
//   tạo lại thành 300k).
// QR3: hóa đơn bị hủy lúc đang chờ QR thì khung QR bị dỡ (không còn
//   ảnh cho khách quét), chỉ còn thông báo hủy.
// FACE1: poll không tự gắn mã lạ chỉ toàn dấu ("___", không chữ/số)
//   cho hội viên đang chờ; mã lạ thật vẫn tự gắn đúng 1 lần.
// FACE2: latestUnknownFace không trả lượt lạ mã chỉ toàn dấu; mã thật
//   vẫn trả; newMemberFromFace không gắn mã chỉ toàn dấu.
// MEM1: đổi phiên (logout/login) giữa lúc tạo hội viên + gói thì dừng
//   ngay sau khi tạo hội viên, xóa hội viên vừa tạo, không tạo gói /
//   thu tiền dưới token phiên mới.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6;
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
const realSetTimeout = global.setTimeout;
const realSetInterval = global.setInterval;
const realClearInterval = global.clearInterval;
global.setTimeout = (fn, ms) => realSetTimeout(fn, Math.min(ms || 0, 10));
const liveIntervals = new Set();
global.setInterval = (fn, ms) => { const h = realSetInterval(fn, 40); liveIntervals.add(h); return h; };
const clearAllIntervals = () => { for (const h of liveIntervals) realClearInterval(h); liveIntervals.clear(); };
const sleep = (ms) => new Promise((r) => realSetTimeout(r, ms));
const failures = [];
function check(name, cond, detail) {
  if (cond) console.log('OK: ' + name);
  else { console.error('FAIL: ' + name + (detail ? ' — ' + detail : '')); failures.push(name); }
}

(async () => {
  // ---------- Phần QR ----------
  const qrPieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    'let vietqrTimer = null;',
    'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
    'let modalSeq = 0;',
    grabFn('closeModal'),
    grabFn('esc'),
    grabFn('cleanLegacyText'),
    grabFn('cleanLegacyKey'),
    grabFn('legacyBool'),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grabFn('invoiceStatus'),
    grabFn('invoiceDebt'),
    grabFn('toggleVietqr'),
  ].join('\n');
  const qrImgEl = { src: '' };
  const qrBoxEl = {
    _html: '',
    set innerHTML(v) { this._html = v; const m = String(v).match(/<img[^>]*src="([^"]*)"/); qrImgEl.src = m ? m[1] : ''; },
    get innerHTML() { return this._html; },
    querySelector(sel) { return sel === 'img' ? qrImgEl : null; },
  };
  const qrStatusEl = { textContent: '' };
  const qrModalEl = { classList: { add() {}, remove() {}, contains() { return false; } } };
  global.document = { querySelector: (sel) => {
    if (sel === '#vietqrBox') return qrBoxEl;
    if (sel === '#vietqrStatus') return qrStatusEl;
    if (sel === '#modal') return qrModalEl;
    if (sel === '.modal-card') return { classList: { add() {}, remove() {} } };
    return null;
  } };
  const qrAmounts = [];
  let qrStatusDebt = 300000;
  let qrCancelled = false;
  async function qrApi(path) {
    if (path.startsWith('/api/vietqr?')) {
      const amount = Number(new URL('http://x' + path).searchParams.get('amount') || 0);
      qrAmounts.push(amount);
      return { url: 'https://img.vietqr.io/QR-' + amount, code: 'HD000001' };
    }
    if (path.startsWith('/api/vietqr/status')) return { paid: false, cancelled: qrCancelled, debt_vnd: qrStatusDebt };
    throw new Error('unexpected ' + path);
  }
  async function runQr({ invoices, amount, debt, cancelled }) {
    qrAmounts.length = 0; qrStatusDebt = debt; qrCancelled = cancelled;
    globalThis.__qrState = { pendingFaceMemberId: null, invoices };
    eval(qrPieces + `\nconst api = qrApi;\nconst toast = () => {};\nconst loadAll = async () => {};\nconst stopEnrollCamera = () => {};\nconst state = globalThis.__qrState;\n;globalThis.__qrRun = (async () => {\nawait toggleVietqr({ value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '${amount}' } }) });\nawait sleep(250);\nreturn { amounts: [...qrAmounts], img: qrImgEl.src, boxHasImg: qrBoxEl.innerHTML.includes('<img') };\n})();\n`);
    const r = await globalThis.__qrRun;
    clearAllIntervals();
    return r;
  }
  const inv300 = [{ id: 1, status: 'unpaid', debt_vnd: 300000, total_vnd: 300000, discount_vnd: 0, paid_vnd: 0 }];
  const r1 = await runQr({ invoices: inv300, amount: '300000', debt: 350000, cancelled: false });
  check('QR1 nợ tăng 300k->350k thì tạo lại QR 350k đúng 1 lần', r1.amounts.length === 2 && r1.amounts[0] === 300000 && r1.amounts[1] === 350000 && r1.img === 'https://img.vietqr.io/QR-350000', JSON.stringify(r1.amounts));
  const r2 = await runQr({ invoices: [], amount: '100000', debt: 300000, cancelled: false });
  check('QR2 hóa đơn vắng trong state: QR 100k không bị tạo lại thành 300k', r2.amounts.length === 1 && r2.amounts[0] === 100000, JSON.stringify(r2.amounts));
  const r3 = await runQr({ invoices: inv300, amount: '300000', debt: 300000, cancelled: true });
  check('QR3 hóa đơn hủy thì khung QR không còn ảnh quét được', !r3.boxHasImg, 'boxHasImg=' + r3.boxHasImg);

  // ---------- Phần poll mặt + latestUnknownFace ----------
  const pollPieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'), grabFn('faceCodeKey'),
    grabFn('legacyId'), grabFn('faceResult'), grabFn('faceMemberExists'), grabFn('checkoutValue'),
    grabFn('checkinSource'), grabFn('legacyDateTimeText'), grabFn('findMemberByFaceCode'), grabFn('isKnownFaceCode'),
    grabFn('trimScanToastQueue'), grabFn('showScanToast'), grabFn('pollFaceEventsOnce'),
    grabFn('latestUnknownFace'),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const asObjectList = [^\n]+/),
  ].join('\n');
  global.document = { querySelector: () => null, createElement: () => null };
  let pollCalls = [];
  let pollFresh = [];
  async function runPoll(fresh) {
    globalThis.__pollState = { token: 'TOKEN-A', pendingFaceMemberId: 7, pendingFaceModalSeq: null, modalSeq: 1, members: [], faceEvents: [], scanToastQueue: [], scanToastShowing: false, consumedFaceEvents: new Set(), lastFaceEventId: 100 };
    pollFresh = fresh; pollCalls = [];
    eval(pollPieces + `\nconst api = async (endpoint, opts) => { pollCalls.push({ endpoint, opts }); if (opts && opts.method === 'POST') return {}; return pollFresh; };\nconst toast = () => {};\nconst closeModal = () => {};\nconst loadAll = async () => {};\nconst state = globalThis.__pollState;\n;globalThis.__pollRun = (async () => { await pollFaceEventsOnce(); return { posts: pollCalls.filter((c) => c.opts && String(c.endpoint).includes('/face-code')) }; })();\n`);
    return globalThis.__pollRun;
  }
  const ev = (id, code) => ({ id, external_member_id: code, member_id: null, result: 'rejected', occurred_at: '2026-12-12 10:00:00' });
  const f1 = await runPoll([ev(101, '___')]);
  check('FACE1 mã lạ chỉ toàn dấu "___" không tự gắn cho HV chờ', f1.posts.length === 0, 'posts=' + f1.posts.length);
  const f1b = await runPoll([ev(102, 'FACE-9')]);
  check('FACE1b mã lạ thật "FACE-9" vẫn tự gắn đúng 1 lần', f1b.posts.length === 1, 'posts=' + f1b.posts.length);
  const nowText = new Date(Date.now() - 30000).toISOString().slice(0, 19).replace('T', ' ');
  function runLatest(events) {
    globalThis.__lateState = { faceEvents: events, consumedFaceEvents: new Set() };
    eval(pollPieces + `\nconst state = globalThis.__lateState;\n;globalThis.__lateRun = latestUnknownFace();\n`);
    return globalThis.__lateRun;
  }
  const l1 = runLatest([{ id: 201, external_member_id: '___', member_id: null, result: 'rejected', occurred_at: nowText }]);
  check('FACE2 latestUnknownFace không trả lượt mã chỉ toàn dấu', l1 == null, JSON.stringify(l1));
  const l2 = runLatest([{ id: 202, external_member_id: 'FACE-8', member_id: null, result: 'rejected', occurred_at: nowText }]);
  check('FACE2b latestUnknownFace vẫn trả lượt mã thật', l2 && l2.id === 202, JSON.stringify(l2));

  // ---------- Phần tạo hội viên + gói đổi phiên ----------
  const p5Pieces = [
    grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
    'let modalSeq = 0;',
    grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'),
    grabFn('legacyBool'), grabFn('invoiceStatus'), grabFn('invoiceDebt'),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grabFn('moneyDigits'), grabFn('scheduleAfterModal'), grabFn('createMemberWithPlan'),
    grab(/const asObjectList = [^\n]+/),
  ].join('\n');
  let p5Calls = [];
  globalThis.__p5State = { token: 'TOKEN-A', invoices: [] };
  p5Calls = [];
  eval(p5Pieces + `\nconst toast = () => {};\nconst loadAll = async () => {};\nconst state = globalThis.__p5State;\nconst api = async (path, opts) => {\n  p5Calls.push({ path, method: opts && opts.method });\n  if (path === '/api/members' && opts && opts.method === 'POST') { state.token = 'TOKEN-B'; return { id: 55 }; }\n  if (path === '/api/subscriptions' && opts && opts.method === 'POST') return { id: 77 };\n  if (path === '/api/invoices') return [{ id: 9, subscription_id: 77, status: 'unpaid', debt_vnd: 500000, total_vnd: 500000, discount_vnd: 0, paid_vnd: 0 }];\n  if (path === '/api/payments' && opts && opts.method === 'POST') return { id: 3 };\n  return {};\n};\n;globalThis.__p5Run = (async () => { try { return await createMemberWithPlan({ full_name: 'Test', phone: '0901', plan_id: '2', paid_amount: '100000', trial_days: 0 }); } catch (e) { return { __error: e.message }; } })();\n`);
  const p5r = await globalThis.__p5Run;
  const subPosts = p5Calls.filter((c) => c.path === '/api/subscriptions');
  const payPosts = p5Calls.filter((c) => c.path === '/api/payments');
  const delPosts = p5Calls.filter((c) => c.path === '/api/members/55' && c.method === 'DELETE');
  check('MEM1 đổi phiên sau khi tạo HV thì KHÔNG tạo gói dưới token mới', subPosts.length === 0, 'subPosts=' + subPosts.length);
  check('MEM1b đổi phiên thì KHÔNG thu tiền ngay dưới token mới', payPosts.length === 0, 'payPosts=' + payPosts.length);
  check('MEM1c hội viên vừa tạo bị xóa dọn (không để mồ côi)', delPosts.length === 1 && Boolean(p5r.__error), 'del=' + delPosts.length + ' err=' + (p5r.__error || ''));

  console.log(failures.length ? `\nHARNESS 194: ${failures.length} FAIL` : '\nHARNESS 194: ALL OK');
  process.exit(failures.length ? 1 : 0);
})().catch((e) => { console.error('HARNESS CRASH: ' + (e && e.stack || e)); process.exit(2); });

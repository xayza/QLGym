// Vòng 209 — logic giao diện JS sâu lần mười lăm.
// A: openModal thay modal cũ dọn pending-face/QR poll/camera enroll;
//    showFaceEnroll vẫn đặt pending sau khi mở modal.
// B: poll gắn mặt, 2 lượt lạ cùng mã một đợt không toast lượt thứ hai.
// C: đổi phiên giữa thao tác hai bước (gắn mặt/thêm hội viên từ mặt)
//    không chạy bước sau dưới token mới; consumedFaceEvents id chuẩn.
// D: loadAll dedup id biến thể; race scan/full: full vẫn áp phần full,
//    members mới của scan không bị full cũ đè.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('missing ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('missing fn ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6;
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
const helpers = [
  grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'), grabFn('faceCodeKey'),
  grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/), grabFn('canonicalRole'), grabFn('esc'),
].join('\n');
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // A: openModal thay modal cũ phải dọn QR poll/camera/pending-face
  {
    const form = { innerHTML: '', querySelectorAll: () => [], querySelector: () => null, onsubmit: null };
    const els = {
      '#modalTitle': { textContent: '' }, '#modalForm': form,
      '#modal': { classList: { add() {}, remove() {}, contains: () => false } },
      '.modal-card': { classList: { add() {}, remove() {} } },
    };
    global.document = { querySelector: (s) => els[s] || null };
    globalThis.__a = { state: { token: 't1', modalSeq: 0, pendingFaceMemberId: 7, pendingFaceModalSeq: 1 }, stopped: 0 };
    const pieces = [helpers,
      'let modalSeq = 1; let modalSaving = false; let vietqrSeq = 5; let vietqrRefreshTimer = null;',
      'let vietqrTimer = setInterval(() => {}, 1000);',
      'let enrollStream = { getTracks: () => [{ stop() { globalThis.__a.stopped++; } }] }; let enrollTimer = setInterval(() => {}, 1000); let enrollGen = 0;',
      grabFn('stopEnrollCamera'), grabFn('closeModal'), grabFn('openModal'), grabFn('showFaceEnroll'),
    ].join('\n');
    eval(pieces + `
      const $ = (s) => document.querySelector(s);
      const state = globalThis.__a.state; const toast = () => {};
      const avatarHtml = () => ''; const moneyDigits = (v) => v;
      openModal('Form khác', '<input name="x">', async () => {});
      globalThis.__a.afterReplace = { pending: state.pendingFaceMemberId, vietqrSeq, vietqrTimer, enrollTimer, stopped: globalThis.__a.stopped };
      showFaceEnroll({ id: 9, full_name: 'A' });
      globalThis.__a.afterEnroll = { pending: state.pendingFaceMemberId, seq: state.pendingFaceModalSeq, modalSeq: state.modalSeq };
      clearInterval(vietqrTimer); clearInterval(enrollTimer);
    `);
    const r = globalThis.__a.afterReplace;
    check('A1 openModal thay modal cũ dọn pending-face', r.pending === null, JSON.stringify(r));
    check('A2 openModal thay modal cũ hủy QR poll', r.vietqrSeq > 5 && r.vietqrTimer === null, JSON.stringify(r));
    check('A3 openModal thay modal cũ tắt camera enroll', r.enrollTimer === null && r.stopped === 1, JSON.stringify(r));
    const e = globalThis.__a.afterEnroll;
    check('A4 showFaceEnroll vẫn đặt pending sau khi mở modal', e.pending === 9 && e.seq === e.modalSeq, JSON.stringify(e));
  }

  // B: poll gắn mặt, 2 lượt lạ cùng mã trong 1 đợt -> không toast lượt thứ hai
  {
    global.document = { querySelector: () => null };
    globalThis.__b = {
      state: { token: 't1', members: [], checkins: [], faceEvents: [], lastFaceEventId: 0,
        pendingFaceMemberId: 7, pendingFaceModalSeq: 3, modalSeq: 3, scanToastQueue: [], scanToastShowing: false },
      calls: [], shown: [],
    };
    const pieces = [helpers, grabFn('legacyBool'), grabFn('faceResult'), grabFn('faceMemberExists'),
      grabFn('trimScanToastQueue'), grabFn('pollFaceEventsOnce')].join('\n');
    eval(pieces + `
      const state = globalThis.__b.state;
      const api = async (p) => { globalThis.__b.calls.push(p);
        if (p.startsWith('/api/face-events?')) return [
          { id: 1, member_id: null, external_member_id: 'FACE-9', result: 'rejected' },
          { id: 2, member_id: null, external_member_id: 'face-9', result: 'rejected' }];
        return {}; };
      const loadAll = async () => {}; const toast = () => {}; const closeModal = () => {};
      const showScanToast = (e) => globalThis.__b.shown.push(e.id);
      globalThis.__b.run = pollFaceEventsOnce();
    `);
    await globalThis.__b.run;
    check('B1 poll gắn mã trùng đợt không toast lượt lạ thứ hai',
      globalThis.__b.shown.length === 0 && globalThis.__b.state.scanToastQueue.length === 0,
      JSON.stringify({ shown: globalThis.__b.shown, queue: globalThis.__b.state.scanToastQueue.map((e) => e.id) }));
  }

  // C1: assignFaceCode đổi phiên sau bước gắn -> không quét lại dưới token mới
  {
    globalThis.__c = { state: { token: 't1', faceEvents: [{ id: 4, external_member_id: 'FACE-9' }],
      members: [{ id: 7, status: 'active' }], checkins: [] }, calls: [] };
    const pieces = [helpers, grabFn('assignFaceCode')].join('\n');
    eval(pieces + `
      const state = globalThis.__c.state; const inFlightActions = new Set();
      const $ = () => ({ value: '7' }); const toast = () => {};
      const memberStatusValue = () => 'active'; const isInsideNow = () => false;
      const reloadAfterAction = async () => {};
      const api = async (p) => { globalThis.__c.calls.push(p);
        if (p.includes('/face-code')) state.token = 't2'; return {}; };
      globalThis.__c.run = assignFaceCode(4);
    `);
    await globalThis.__c.run;
    check('C1 assignFaceCode đổi phiên không quét lại', !globalThis.__c.calls.includes('/api/face-events'),
      JSON.stringify(globalThis.__c.calls));
  }

  // C2: newMemberFromFace đổi phiên sau tạo hội viên -> không gắn/quét dưới token mới;
  //     consumedFaceEvents lưu id chuẩn (biến thể '２' -> 2)
  {
    for (const [label, changeToken] of [['C2', true], ['C3', false]]) {
      globalThis.__d = { state: { token: 't1', faceEvents: [{ id: '２', external_member_id: 'FACE-9', result: 'rejected' }] },
        calls: [], onSubmit: null };
      const pieces = [helpers, grabFn('newMemberFromFace')].join('\n');
      eval(pieces + `
        const state = globalThis.__d.state; const toast = () => {};
        const latestUnknownFace = () => null; const faceEventImage = () => '';
        const memberForm = () => '<input>';
        const openModal = (t, h, fn) => { globalThis.__d.onSubmit = fn; };
        const createMemberWithPlan = async () => { ${changeToken ? "state.token = 't2';" : ''} return { id: 7 }; };
        const scheduleAfterModal = () => {};
        const api = async (p) => { globalThis.__d.calls.push(p); return {}; };
        newMemberFromFace(2);
        globalThis.__d.run = globalThis.__d.onSubmit({ plan_id: '1', trial_days: '0' });
      `);
      await globalThis.__d.run;
      if (changeToken) {
        check('C2 newMemberFromFace đổi phiên không gắn/quét tiếp', globalThis.__d.calls.length === 0,
          JSON.stringify(globalThis.__d.calls));
      } else {
        check('C3 consumedFaceEvents lưu id chuẩn', globalThis.__d.state.consumedFaceEvents?.has(2),
          JSON.stringify([...(globalThis.__d.state.consumedFaceEvents || [])]));
      }
    }
  }

  // D: loadAll dedup id biến thể + race scan/full không hủy lượt full
  {
    global.document = { querySelector: () => null };
    let fullResolve;
    globalThis.__e = {
      state: { token: 't1', user: { role: 'admin' }, members: [], checkins: [], faceEvents: [],
        invoices: [], lastFaceEventId: null, notifications: [] },
      mode: 'dedup',
    };
    const pieces = [helpers, 'let loadAllSeq = 0;', grabFn('loadAll')].join('\n');
    eval(pieces + `
      const state = globalThis.__e.state; const $ = () => null;
      const renderAll = () => {}; const loadReport = async () => true;
      const api = async (p) => {
        const mode = globalThis.__e.mode;
        if (mode === 'dedup') {
          if (p === '/api/members') return [{ id: 2, full_name: 'A' }, { id: '２', full_name: 'A trùng' }, { id: 3, full_name: 'B' }];
          if (p === '/api/invoices') return [{ id: 5 }, { id: '５' }];
          return [];
        }
        // race: full chậm, scan nhanh
        if (p === '/api/members') {
          if (globalThis.__e.fullMembers) return globalThis.__e.fullMembers;
          return [{ id: 2, full_name: 'Mới (scan)' }];
        }
        if (p === '/api/invoices') return [{ id: 9 }];
        return [];
      };
      globalThis.__e.loadAll = loadAll;
      globalThis.__e.setSeq = (v) => { loadAllSeq = v; };
    `);
    await globalThis.__e.loadAll();
    check('D1 loadAll dedup hội viên/hóa đơn id biến thể',
      globalThis.__e.state.members.length === 2 && globalThis.__e.state.invoices.length === 1,
      JSON.stringify({ m: globalThis.__e.state.members.length, i: globalThis.__e.state.invoices.length }));

    // race: full bắt đầu trước (members cũ, chờ), scan xong trước (members mới),
    // full về sau phải áp phần full (invoices) nhưng không đè members mới của scan.
    globalThis.__e.mode = 'race';
    globalThis.__e.state.members = []; globalThis.__e.state.invoices = [];
    let releaseFull;
    globalThis.__e.fullMembers = new Promise((r) => { releaseFull = () => r([{ id: 2, full_name: 'Cũ (full)' }]); });
    const fullPromise = globalThis.__e.loadAll();
    await sleep(10);
    globalThis.__e.fullMembers = null; // scan lấy members mới ngay
    await globalThis.__e.loadAll(true);
    releaseFull();
    await fullPromise;
    check('D2 race scan/full: full vẫn áp invoices', globalThis.__e.state.invoices.length === 1 && globalThis.__e.state.invoices[0].id === 9,
      JSON.stringify(globalThis.__e.state.invoices));
    check('D3 race scan/full: members mới của scan không bị full cũ đè',
      globalThis.__e.state.members[0]?.full_name === 'Mới (scan)',
      JSON.stringify(globalThis.__e.state.members));
  }

  console.log(failures ? `PROBE RED ${failures}` : 'PROBE GREEN');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });

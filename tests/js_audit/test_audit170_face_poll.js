// Vòng 170: poll tự gắn mặt lạ cho hội viên đang chờ đăng ký mặt không
// được đoán mò khi hai người lạ quét cùng một đợt poll (2,5 giây):
// lấy lượt đầu tiên thì gắn nhầm mã của người đứng trước cho hội viên
// mới. Chỉ tự gắn khi mọi mặt lạ trong đợt cùng một mã (quét đúp cùng
// mã vẫn gắn như cũ); hai mã khác nhau thì để cả hai hiện toast/thẻ
// mặt lạ cho lễ tân chọn tay.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  async function runPoll(batch) {
    const state = {
      token: 't', lastFaceEventId: 10, pendingFaceMemberId: 9,
      scanToastQueue: [], scanToastShowing: false,
    };
    const calls = [];
    const shown = [];
    async function api(path, opts) {
      calls.push(path + (opts && opts.body ? ' ' + opts.body : ''));
      if (path.startsWith('/api/face-events')) return batch;
      if (path === '/api/members/9/face-code') return {};
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    function toast() {}
    function closeModal() {}
    function showScanToast(event) { shown.push(event); state.scanToastShowing = true; }
    function faceMemberExists(e) { return legacyId(e.member_id) === 5; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    return { state, calls, shown };
  }

  // Một mặt lạ: tự gắn như cũ, hội viên chờ được giải phóng.
  {
    const { state, calls } = await runPoll([
      { id: 11, result: 'rejected', member_id: null, external_member_id: 'ONLYFACE' },
    ]);
    check('1 mặt lạ thì tự gắn cho hội viên chờ', () => {
      if (!calls.some((c) => c.startsWith('/api/members/9/face-code') && c.includes('ONLYFACE'))) throw new Error('calls=' + JSON.stringify(calls));
      if (state.pendingFaceMemberId !== null) throw new Error('hội viên chờ chưa được giải phóng');
    });
  }

  // Hai mặt lạ khác mã cùng đợt: không gắn mã nào, cả hai hiện toast,
  // hội viên chờ vẫn chờ để lễ tân chọn tay.
  {
    const { state, calls, shown } = await runPoll([
      { id: 11, result: 'rejected', member_id: null, external_member_id: 'STRANGER-A' },
      { id: 12, result: 'rejected', member_id: null, external_member_id: 'STRANGER-B' },
    ]);
    check('2 mặt lạ khác mã cùng đợt thì không tự gắn', () => {
      if (calls.some((c) => c.startsWith('/api/members/9/face-code'))) throw new Error('đã gắn nhầm: ' + JSON.stringify(calls));
      if (state.pendingFaceMemberId !== 9) throw new Error('hội viên chờ bị giải phóng oan');
    });
    check('2 mặt lạ khác mã cùng đợt đều hiện toast', () => {
      const seen = [...state.scanToastQueue, ...shown].map((e) => e.external_member_id);
      if (!seen.includes('STRANGER-A') || !seen.includes('STRANGER-B')) throw new Error('thiếu toast: ' + JSON.stringify(seen));
    });
  }

  // Quét đúp cùng một mã: vẫn tự gắn (cùng một người).
  {
    const { calls } = await runPoll([
      { id: 11, result: 'rejected', member_id: null, external_member_id: 'SAMEFACE' },
      { id: 12, result: 'rejected', member_id: null, external_member_id: 'SAMEFACE' },
    ]);
    check('quét đúp cùng mã vẫn tự gắn', () => {
      const attached = calls.filter((c) => c.startsWith('/api/members/9/face-code'));
      if (attached.length !== 1 || !attached[0].includes('SAMEFACE')) throw new Error('calls=' + JSON.stringify(calls));
    });
  }

  // Một mặt lạ + một lượt đã nhận diện: chỉ gắn mặt lạ duy nhất.
  {
    const { calls } = await runPoll([
      { id: 11, result: 'accepted', member_id: 5, external_member_id: 'KNOWN1' },
      { id: 12, result: 'rejected', member_id: null, external_member_id: 'ONLYFACE' },
    ]);
    check('1 mặt lạ + 1 lượt nhận diện thì gắn đúng mặt lạ', () => {
      const attached = calls.filter((c) => c.startsWith('/api/members/9/face-code'));
      if (attached.length !== 1 || !attached[0].includes('ONLYFACE')) throw new Error('calls=' + JSON.stringify(calls));
    });
  }

  if (failures.length) {
    console.error('FAILURES:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit170_face_poll');
})();

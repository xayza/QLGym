// Vòng 55: poll gắn mặt chờ không hiện toast rejected của lượt lạ vừa gắn,
// gắn mặt cho hội viên hết gói không quét lại thành rejected, danh sách
// mặt lạ không trùng mã khác hoa thường, camera laptop khớp đúng mã vừa chụp.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  // Poll: gắn mặt chờ thành công thì lượt lạ đó không hiện toast rejected nữa
  {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: 9, scanToastQueue: [], scanToastShowing: false };
    const shown = [];
    async function api(path, opts) {
      if (path.startsWith('/api/face-events')) {
        return [{ id: 1, result: 'rejected', member_id: null, external_member_id: 'NEWFACE' }];
      }
      if (path === '/api/members/9/face-code') return {};
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    function toast() {}
    function closeModal() {}
    function showScanToast(event) { shown.push(event); state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    check('gắn mặt chờ xong không toast rejected lượt lạ', () => {
      if (shown.some((e) => e.result === 'rejected')) {
        throw new Error('vẫn hiện toast rejected: ' + JSON.stringify(shown));
      }
      if (state.scanToastQueue.some((e) => e.result === 'rejected')) {
        throw new Error('hàng đợi còn rejected');
      }
    });
  }

  // assignFaceCode: hội viên hết gói chỉ gắn mã, không quét lại; đang có
  // gói thì quét để điểm danh luôn.
  for (const [status, expectScan] of [['expired', false], ['active', true], ['trial', true]]) {
    const state = {
      faceEvents: [{ id: 7, external_member_id: 'FACE7' }],
      members: [{ id: 3, status }],
    };
    const calls = [];
    async function api(path) { calls.push(path); return {}; }
    async function loadAll() {}
    function toast() {}
    function $(sel) { return sel === '#unknownMember-7' ? { value: '3' } : null; }
    eval([
      grab(/async function reloadAfterAction\(successMessage = ''\) \{[\s\S]*?\n\}/),
      grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await assignFaceCode(7);
    check(`gắn mặt hội viên ${status} quét lại=${expectScan}`, () => {
      const scanned = calls.includes('/api/face-events');
      if (scanned !== expectScan) throw new Error('calls=' + JSON.stringify(calls));
      if (!calls.includes('/api/members/3/face-code')) throw new Error('chưa gắn mã');
    });
  }

  // Danh sách mặt lạ: cùng mã khác hoa thường chỉ hiện một dòng (mới nhất)
  check('mặt lạ trùng mã khác hoa thường gộp một dòng', () => {
    eval([grab(/const asObjectList = [^\n]+/), grab(/function dedupeUnknownFaces\(events\) \{[\s\S]*?\n\}/)].join('\n'));
    const out = dedupeUnknownFaces([
      { id: 3, result: 'rejected', member_id: null, external_member_id: 'face9' },
      { id: 2, result: 'rejected', member_id: null, external_member_id: 'FACE9' },
      { id: 1, result: 'rejected', member_id: null, external_member_id: 'OTHER' },
      { id: 4, result: 'checkin', member_id: 5, external_member_id: 'HV0005' },
    ]);
    if (out.length !== 2 || out[0].id !== 3) throw new Error(JSON.stringify(out));
  });

  // Camera laptop: mã chụp phải khó trùng và khớp đúng lượt vừa chụp,
  // không vớ lượt lạ khác vừa quét ở máy DAHAHI trong 2 phút.
  check('camera khớp đúng mã vừa chụp', () => {
    const fn = grab(/async function showCameraEnroll\(\) \{[\s\S]*?\n\}/);
    if (!fn.includes('external_member_id === code')) {
      throw new Error('showCameraEnroll không khớp theo mã vừa chụp');
    }
    if (fn.includes('Math.random() * 9000)')) {
      throw new Error('mã camera vẫn chỉ 9000 khả năng, dễ trùng mã mặt đã gắn');
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit55 face poll');
})();

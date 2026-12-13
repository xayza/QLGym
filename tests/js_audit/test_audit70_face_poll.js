// Vòng 70: poll gắn mặt chờ — hội viên đã quét nhận diện thành công trong
// cùng đợt thì không gắn mã mặt lạ của người khác; ảnh toast từ raw cũ
// không nhận URL scheme lạ/khổng lồ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'faceMemberExists', 'legacyBool', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: 9, pendingFaceModalSeq: 1, modalSeq: 1, scanToastQueue: [], scanToastShowing: false };
    const calls = [];
    async function api(path) {
      calls.push(path);
      if (path.startsWith('/api/face-events')) {
        return [
          { id: 1, result: 'rejected', member_id: null, external_member_id: 'STRANGER' },
          { id: 2, result: 'checkin', member_id: 9, external_member_id: 'HV0009' },
        ];
      }
      return {};
    }
    async function loadAll() {}
    function toast() {}
    function closeModal() {}
    function showScanToast(event) { state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    check('hội viên đã nhận diện thì không gắn mã lạ', () => {
      if (calls.some((p) => p.includes('face-code'))) {
        throw new Error('vẫn gắn mã lạ: ' + JSON.stringify(calls));
      }
      if (state.pendingFaceMemberId !== null) throw new Error('chưa đóng trạng thái chờ');
    });
  }

  check('ảnh toast raw scheme lạ/khổng lồ bị bỏ', () => {
    eval(grab(/function faceEventImage\(event\) \{[\s\S]*?\n\}/));
    const bad = faceEventImage({ raw_payload: JSON.stringify({ image: 'javascript:alert(1)' }) });
    if (bad) throw new Error('nhận javascript: ' + bad);
    const huge = faceEventImage({ raw_payload: JSON.stringify({ image: 'data:image/png;base64,' + 'A'.repeat(500000) }) });
    if (huge) throw new Error('nhận data khổng lồ');
    const good = faceEventImage({ image_url: 'https://example.com/a.jpg' });
    if (good !== 'https://example.com/a.jpg') throw new Error('mất ảnh sạch: ' + good);
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit70 face poll');
})();

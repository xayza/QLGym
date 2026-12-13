// Vòng 40: toast/poll quét mặt — loadAll lỗi không nuốt toast, gắn mã mặt
// chờ khi lượt lạ không phải lượt mới nhất, ảnh lồng trong data, toast enrolled.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  // faceEventImage: ảnh lồng data/person + khóa avatar
  {
    eval(grab(/function faceEventImage\(event\) \{[\s\S]*?\n\}/));
    check('ảnh lồng data.attenImage', () => {
      const out = faceEventImage({ raw_payload: JSON.stringify({ data: { attenImage: '/faces/a.jpg' } }) });
      if (out !== '/faces/a.jpg') throw new Error(JSON.stringify(out));
    });
    check('ảnh image_url từ API (không còn raw_payload)', () => {
      const out = faceEventImage({ image_url: '/faces/c.jpg' });
      if (out !== '/faces/c.jpg') throw new Error(JSON.stringify(out));
    });
    check('ảnh khóa avatar', () => {
      const out = faceEventImage({ raw_payload: JSON.stringify({ avatar: '/faces/b.jpg' }) });
      if (out !== '/faces/b.jpg') throw new Error(JSON.stringify(out));
    });
  }

  // Poll: loadAll lỗi vẫn hiện toast lượt quét mới
  {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false };
    async function api(path) {
      if (path.startsWith('/api/face-events')) return [{ id: 1, result: 'checkin', member_id: 1 }];
      throw new Error('unexpected ' + path);
    }
    async function loadAll() { throw new Error('mạng chập'); }
    function toast() {}
    function closeModal() {}
    let shown = 0;
    function showScanToast() { shown++; state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    check('loadAll lỗi không nuốt toast', () => {
      if (shown !== 1) throw new Error(`hiện toast ${shown} lần`);
    });
  }

  // Poll: đang chờ gắn mặt, lượt lạ không phải lượt mới nhất vẫn gắn được
  {
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: 9, scanToastQueue: [], scanToastShowing: false };
    let assigned = null;
    async function api(path, opts) {
      if (path.startsWith('/api/face-events')) {
        return [
          { id: 1, result: 'rejected', member_id: null, external_member_id: 'NEWFACE' },
          { id: 2, result: 'checkin', member_id: 5, external_member_id: 'HV0005' },
        ];
      }
      if (path === '/api/members/9/face-code') { assigned = JSON.parse(opts.body).external_member_id; return {}; }
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    function toast() {}
    function closeModal() {}
    function showScanToast() { state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await pollFaceEvents();
    check('gắn mã mặt khi lượt lạ không phải mới nhất', () => {
      if (assigned !== 'NEWFACE') throw new Error('assigned=' + assigned);
    });
  }

  // Toast enrolled không báo check-in thành công
  check('toast enrolled có tiêu đề riêng', () => {
    const fn = grab(/function showScanToast\(event, durationMs = 7000\) \{[\s\S]*?\n\}/);
    if (!fn.includes("'enrolled'")) throw new Error('showScanToast không xét result enrolled');
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit40 face toast');
})();

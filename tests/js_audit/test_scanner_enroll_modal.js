// Modal chờ quét mặt DAH-1017 (2026-12-14): Thêm hội viên luôn chờ
// máy quét (khung mặt dọc, trạng thái kết nối rõ), chưa thấy máy thì
// hướng dẫn cắm nguồn/LAN + Tìm lại + Nhập tay; camera máy tính chỉ
// hẳn khỏi bản khách. Nhận mặt qua poll hiện kết quả rồi chuyển form
// tên/SĐT kèm ảnh + nút Xóa ảnh người cũ.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const css = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/styles.css'), 'utf8');

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function grab(name) {
  const match = src.match(new RegExp(`(?:async )?function ${name}\\([\\s\\S]*?\\n\\}`));
  if (!match) throw new Error(`missing ${name}`);
  return match[0];
}

// --- Trạng thái đã kết nối / đang tìm ---
let modalTitle = '';
let modalHtml = '';
let fromFaceCalls = [];
const state = {
  lanDevice: { status: 'found', device_ip: '192.168.1.50' },
  modalSeq: 7,
  pendingNewMemberFaceSeq: null,
  pendingFaceEventId: null,
  consumedFaceEvents: new Set(),
  faceDiscarded: false,
  members: [],
  enrollSession: null,
  faceEvents: [],
};
let modalSubmit = null;
global.document = { querySelector: () => ({ textContent: '' }) };
function openModal(title, html, onSubmit) { modalTitle = title; modalHtml = html; modalSubmit = onSubmit; }
function newMemberFromFace(id) { fromFaceCalls.push(id); }
function latestUnknownFace() { return null; }
function nonnegativeInt(v) { return Math.max(Math.trunc(Number(v)) || 0, 0); }
eval([
  grab('cleanLegacyText'), grab('esc'), grab('legacyId'),
  grab('lanScannerConnected'), grab('scannerWaitHtml'),
  grab('showLanEnroll'), grab('normalizeEnrollPhone'), grab('newMember'),
].join('\n'));

showLanEnroll();
check('connected title', modalTitle, 'Quét mặt bằng máy DAH-1017');
check('connected pill', modalHtml.includes('Đã kết nối máy quét (192.168.1.50)'), true);
check('portrait frame', modalHtml.includes('scanner-frame')
  && modalHtml.includes('scanner-oval'), true);
check('scan line', modalHtml.includes('scanner-line'), true);
check('guide hidden connected', modalHtml.includes('scanner-guide hidden'), true);
check('retry hidden connected', modalHtml.includes('id="lanEnrollRetry" class="primary hidden"'), true);
check('manual button', modalHtml.includes('onclick="manualMemberEntry()">Nhập tay không quét</button>'), true);
check('cancel button', modalHtml.includes('onclick="closeModal()">Hủy</button>'), true);
check('no camera option', /camera|getUserMedia/i.test(modalHtml), false);
check('no video element', modalHtml.includes('<video'), false);
check('waits poll', state.pendingNewMemberFaceSeq, 7);
check('heading', modalHtml.includes('Đưa mặt vào máy quét'), true);

state.lanDevice = { status: 'searching' };
showLanEnroll();
check('searching pill', modalHtml.includes('Đang tìm máy quét trong mạng'), true);
check('searching guide power', modalHtml.includes('cắm nguồn'), true);
check('searching guide lan', modalHtml.includes('Dây mạng LAN'), true);
check('searching guide same network', modalHtml.includes('chung một mạng'), true);
check('searching guide visible', modalHtml.includes('scanner-guide hidden'), false);
check('retry visible', modalHtml.includes('onclick="retryLanEnroll(this)">Tìm lại máy quét</button>'), true);
check('searching manual', modalHtml.includes('Nhập tay không quét'), true);
state.lanDevice = null;
showLanEnroll();
check('no device searching pill', modalHtml.includes('Đang tìm máy quét trong mạng'), true);

// Luồng chuẩn: Thêm hội viên nhập tên/SĐT trước, không camera.
newMember();
check('newMember preform title', modalTitle, 'Thêm hội viên');
check('newMember preform fields', modalHtml.includes('name="full_name"')
  && modalHtml.includes('name="phone"')
  && modalHtml.includes('Nhập tay không quét'), true);
state.lanDevice = { status: 'found', device_ip: '192.168.1.50' };
check('no getUserMedia in app', src.includes('getUserMedia'), false);
check('no camera enroll fn', src.includes('showCameraEnroll'), false);
check('no frameQuality fn', src.includes('frameQuality'), false);

// --- Poll cập nhật pill/guide/retry khi trạng thái đổi ---
const els = {};
function fakeEl() {
  return {
    className: '', textContent: '', innerHTML: '',
    _classes: new Set(),
    classList: {
      toggle(name, force) {
        if (force) this._owner._classes.add(name);
        else this._owner._classes.delete(name);
      },
      add(name) { this._owner._classes.add(name); },
      remove(name) { this._owner._classes.delete(name); },
      contains(name) { return this._owner._classes.has(name); },
    },
  };
}
['#lanEnrollPill', '#lanEnrollPillText', '.scanner-enroll',
  '#lanEnrollGuide', '#lanEnrollRetry', '#lanEnrollWaiting',
  '#scannerOval', '#scannerHeading', '#scannerSub', '#scannerActions']
  .forEach((sel) => { els[sel] = fakeEl(); els[sel].classList._owner = els[sel]; });
global.document = {
  querySelector: (sel) => els[sel] || null,
  body: { contains: () => true },
};
eval(grab('updateLanEnrollModal'));
state.lanDevice = { status: 'found', device_ip: '192.168.1.60' };
updateLanEnrollModal();
check('update pill connected', els['#lanEnrollPillText'].textContent,
  'Đã kết nối máy quét (192.168.1.60)');
check('update guide hidden', els['#lanEnrollGuide']._classes.has('hidden'), true);
check('update retry hidden', els['#lanEnrollRetry']._classes.has('hidden'), true);
state.lanDevice = { status: 'searching' };
updateLanEnrollModal();
check('update pill searching', els['#lanEnrollPillText'].textContent,
  'Đang tìm máy quét trong mạng…');
check('update guide shown', els['#lanEnrollGuide']._classes.has('hidden'), false);
check('update retry shown', els['#lanEnrollRetry']._classes.has('hidden'), false);

// --- Tìm lại: gọi lanScan, khóa nút trong lúc tìm ---
let scanCalls = 0;
async function lanScan() { scanCalls += 1; }
eval(grab('retryLanEnroll'));
(async () => {
  const button = { disabled: false, textContent: 'Tìm lại máy quét' };
  await retryLanEnroll(button);
  check('retry calls lanScan', scanCalls, 1);
  check('retry button restored', button.disabled, false);
  check('retry button label', button.textContent, 'Tìm lại máy quét');

  // --- Xóa ảnh người cũ: bỏ ảnh/mã chờ, chờ khách thật quét lại ---
  const formEls = { avatar_path: { value: 'data/faces/old.jpg' } };
  const preview = { innerHTML: '<img>' };
  const hint = { textContent: '' };
  let discardRemoved = false;
  global.$ = (sel) => ({
    '#modalForm': { elements: formEls },
    '#memberAvatarPreview': preview,
    '#memberAvatarHint': hint,
    '#discardFaceBtn': { remove: () => { discardRemoved = true; } },
  }[sel] || null);
  function avatarHtml() { return '<span>?</span>'; }
  function toast() {}
  state.modalSeq = 11;
  eval(grab('discardPendingFace'));
  discardPendingFace(42);
  check('discard consumed', state.consumedFaceEvents.has(42), true);
  check('discard avatar cleared', formEls.avatar_path.value, '');
  check('discard hint', hint.textContent.includes('Đã xóa ảnh người trước'), true);
  check('discard button removed', discardRemoved, true);
  check('discard waits rescan', state.pendingNewMemberFaceSeq, 11);

  // Nhận mặt qua poll -> form tên/SĐT kèm ảnh + nút xóa ảnh.
  check('poll opens member form',
    src.includes('newMemberFromFace(pendingUnknown.id)'), true);
  check('member form discard button',
    src.includes('id="discardFaceBtn"')
      && src.includes('Không phải người này — Xóa ảnh'), true);
  check('member form name phone',
    src.includes('name="full_name"') && src.includes('name="phone"'), true);

  // --- Kết quả đã nhận mặt: Dùng ảnh này / Quét lại ---
  function legacyDateTimeText(v) { return String(v || ''); }
  eval([grab('faceEventImage'), grab('showScannerNotice'),
    grab('continueScannerResult'), grab('discardScannerResult'),
    grab('showScannerResult')].join('\n'));
  state.modalSeq = 20;
  els['.scanner-enroll']._classes.delete('received');
  showScannerResult({ id: 101, external_member_id: 'FACE-OLD',
    image_url: '/faces/old.jpg', occurred_at: '2026-12-14 09:40:00' });
  check('result heading', els['#scannerHeading'].textContent, 'Đã nhận mặt');
  check('result image shown', els['#scannerOval'].innerHTML.includes('/faces/old.jpg'), true);
  check('result use button', els['#scannerActions'].innerHTML.includes('>Dùng ảnh này</button>'), true);
  check('result rescan button', els['#scannerActions'].innerHTML.includes('>Quét lại</button>'), true);
  check('result code shown', els['#scannerSub'].textContent.includes('FACE-OLD'), true);
  // Quét lại: bỏ ảnh+mã cũ, quay về chờ quét.
  discardScannerResult(101);
  check('rescan consumed old', state.consumedFaceEvents.has(101), true);
  check('rescan back to waiting', modalHtml.includes('Đưa mặt vào máy quét'), true);
  check('rescan pending seq', state.pendingNewMemberFaceSeq, 20);
  // Lượt mới thay kết quả cũ, Dùng ảnh này chỉ dùng mã mới.
  els['.scanner-enroll']._classes.delete('received');
  showScannerResult({ id: 102, external_member_id: 'FACE-NEW',
    image_url: '/faces/new.jpg', occurred_at: '2026-12-14 09:41:00' });
  check('rescan new image', els['#scannerOval'].innerHTML.includes('/faces/new.jpg')
    && !els['#scannerOval'].innerHTML.includes('old.jpg'), true);
  check('rescan new action id', els['#scannerActions'].innerHTML.includes('continueScannerResult(102)')
    && !els['#scannerActions'].innerHTML.includes('(101)'), true);
  fromFaceCalls = [];
  continueScannerResult(102);
  check('use image new only', fromFaceCalls.join(','), '102');
  // Ảnh chất lượng thấp: gợi ý quét lại ngay.
  els['.scanner-enroll']._classes.delete('received');
  showScannerResult({ id: 103, external_member_id: 'FACE-BLUR',
    image_url: '/faces/blur.jpg', occurred_at: '2026-12-14 09:42:00',
    raw_payload: JSON.stringify({ quality: 30 }) });
  check('blur hint rescan', els['#scannerSub'].textContent.includes('chất lượng ảnh thấp'), true);
  // Bị từ chối/chưa đọc được mặt: báo trong modal, giữ chờ.
  els['.scanner-enroll']._classes.delete('received');
  showScannerNotice('Máy chưa đọc được mặt — đưa mặt gần hơn, nhìn thẳng và giữ yên vài giây.');
  check('notice shown', els['#lanEnrollWaiting'].innerHTML.includes('chưa đọc được mặt'), true);

  // --- Luồng chuẩn: tên/SĐT -> cấp mã -> chờ mẫu -> quét thử ---
  const apiCalls = [];
  global.api = async (path, opts) => {
    apiCalls.push([path, JSON.parse(opts.body)]);
    return { message: 'Đã gửi hồ sơ xuống máy quét' };
  };
  global.closeModal = () => { modalTitle = ''; };
  global.findMemberByFaceCode = () => null;
  eval(grab('cancelEnrollSession'));
  state.members = [{ full_name: 'Người Cũ', phone: '0901234567' }];
  newMember();
  let dupError = '';
  try {
    await modalSubmit({ full_name: 'Khách Mới', phone: '0901234567' });
  } catch (error) { dupError = error.message; }
  check('dup phone blocked', dupError.includes('đã có hồ sơ'), true);
  state.members = [];
  newMember();
  const keep = await modalSubmit({ full_name: 'Khách Mới',
    phone: '+84 901 234 568', birth_date: '1990-05-15' });
  check('preform keep open', keep.keepOpen, true);
  check('enroll session code phone', state.enrollSession.code, '0901234568');
  check('enroll api called', apiCalls.some(([path, body]) =>
    path === '/api/lan-device/enroll' && body.code === '0901234568'), true);
  check('waiting modal code', modalHtml.includes('0901234568')
    && modalHtml.includes('Hủy đăng ký'), true);
  // Nhận mẫu -> Dùng ảnh này -> quét thử nhận diện.
  state.modalSeq = 30;
  state.pendingNewMemberFaceSeq = 30;
  els['.scanner-enroll']._classes.delete('received');
  showScannerResult({ id: 201, external_member_id: '0901234568',
    occurred_at: '2026-12-14 09:50:00' });
  check('session stage result', state.enrollSession.stage, 'result');
  continueScannerResult(201);
  check('session stage test', state.enrollSession.stage, 'test');
  check('test heading', els['#scannerHeading'].textContent,
    'Quét thử nhận diện');
  check('test waits poll', state.pendingNewMemberFaceSeq, 30);
  // Hủy: dọn hồ sơ chờ trên máy, bỏ phiên.
  await cancelEnrollSession();
  check('cancel clears session', state.enrollSession, null);
  check('cancel delete user api', apiCalls.some(([path, body]) =>
    path === '/api/lan-device/delete-user'
    && body.code === '0901234568'), true);
  check('cancel consumed event', state.consumedFaceEvents.has(201), true);

  // --- Hình trực tiếp từ máy quét trong modal ---
  ['#scannerLiveImg', '#scannerLiveBadge', '#scannerLiveStatus',
    '#scannerLiveActions'].forEach((sel) => {
    els[sel] = fakeEl(); els[sel].classList._owner = els[sel];
    els[sel]._classes.add('hidden');
  });
  state.lanDevice = { status: 'found', device_ip: '192.168.1.50' };
  showLanEnroll();
  check('live img in modal', modalHtml.includes('id="scannerLiveImg"')
    && modalHtml.includes('alt="Hình trực tiếp từ máy quét"'), true);
  check('live badge in modal',
    modalHtml.includes('Hình trực tiếp từ máy quét'), true);
  check('live probing status',
    modalHtml.includes('Đang dò hình trực tiếp từ máy quét'), true);
  check('live retry + diagnostics buttons',
    modalHtml.includes('onclick="retryScannerLive(this)">Thử lại hình trực tiếp</button>')
    && modalHtml.includes('onclick="exportLanDiagnostics(this)">Xuất chẩn đoán</button>'),
    true);
  eval([grab('stopScannerLive'), grab('scannerLiveEls'),
    grab('showScannerLiveUnsupported'), grab('refreshScannerLiveFrame'),
    grab('startScannerLive'), grab('retryScannerLive'),
    grab('exportLanDiagnostics')].join('\n'));
  check('export diagnostics endpoint',
    grab('exportLanDiagnostics').includes('/api/lan-device/diagnostics'),
    true);
  const liveApiCalls = [];
  global.api = async (path) => {
    liveApiCalls.push(path);
    return { supported: true, kind: 'snapshot',
      note: 'Hình trực tiếp từ máy quét' };
  };
  state.modalSeq = 40;
  await startScannerLive();
  check('live-view called', liveApiCalls.join(','),
    '/api/lan-device/live-view');
  check('live img shown', els['#scannerLiveImg']._classes.has('hidden'),
    false);
  check('live badge shown',
    els['#scannerLiveBadge']._classes.has('hidden'), false);
  check('live frame src proxy',
    String(els['#scannerLiveImg'].src || '')
      .startsWith('/api/lan-device/live-frame?t='), true);
  check('live status text',
    els['#scannerLiveStatus'].textContent
      .includes('Hình trực tiếp từ máy quét'), true);
  check('live interval running', Boolean(state.scannerLive?.timer), true);
  check('live wrap class', els['.scanner-enroll']._classes.has('live'),
    true);
  stopScannerLive();
  check('live interval cleanup on stop', state.scannerLive, null);
  // Máy chưa cấp hình: ghi rõ + nút chẩn đoán hiện, không img giả.
  global.api = async () => ({ supported: false, kind: '',
    note: 'Máy chưa cấp hình trực tiếp qua LAN.' });
  await startScannerLive();
  check('unsupported status clear',
    els['#scannerLiveStatus'].textContent
      .includes('Máy chưa cấp hình trực tiếp'), true);
  check('unsupported actions shown',
    els['#scannerLiveActions']._classes.has('hidden'), false);
  check('unsupported img hidden',
    els['#scannerLiveImg']._classes.has('hidden'), true);
  check('unsupported no interval', state.scannerLive?.timer, null);
  // Đang có hình mà nhận kết quả quét: dừng interval, ẩn hình trực tiếp.
  global.api = async () => ({ supported: true, kind: 'mjpeg',
    note: 'Hình trực tiếp từ máy quét' });
  await startScannerLive();
  check('live interval before result',
    Boolean(state.scannerLive?.timer), true);
  els['.scanner-enroll']._classes.delete('received');
  showScannerResult({ id: 301, external_member_id: 'FACE-LIVE',
    image_url: '/faces/live.jpg', occurred_at: '2026-12-14 10:00:00' });
  check('result stops live interval', state.scannerLive, null);
  check('result hides live img',
    els['#scannerLiveImg']._classes.has('hidden'), true);
  check('result use/rescan kept',
    els['#scannerActions'].innerHTML.includes('>Dùng ảnh này</button>')
    && els['#scannerActions'].innerHTML.includes('>Quét lại</button>'),
    true);
  check('closeModal stops live',
    grab('closeModal').includes('stopScannerLive()'), true);
  check('css live img cover',
    /\.scanner-live-img \{[^}]*object-fit: cover/.test(css), true);
  check('css live oval transparent',
    css.includes('.scanner-enroll.live .scanner-oval'), true);

  // Khung dọc trong CSS: scanner aspect 3/4, nền sáng.
  check('css scanner portrait',
    /\.scanner-frame \{[^}]*aspect-ratio: 3 \/ 4/.test(css), true);
  check('css no camera frame', css.includes('.face-frame'), false);
  check('css light scanner frame',
    /\.scanner-frame \{[^}]*#eff6ff/.test(css)
      && !/\.scanner-frame \{[^}]*#0b1120/.test(css), true);
  check('css scan animation', css.includes('@keyframes scanner-line-move'), true);
  check('css reduced motion', css.includes('prefers-reduced-motion'), true);

  if (failed) { console.log(`${failed} check(s) failed`); process.exit(1); }
  console.log('scanner enroll modal harness OK');
})();

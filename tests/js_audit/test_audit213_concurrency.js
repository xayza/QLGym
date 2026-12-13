// Vòng 213: poll gắn mã mặt cho hội viên chờ cũ về sau không được
// xóa pending/đóng modal đăng ký mặt của hội viên mới; sửa form cài
// đặt VietQR/DAHAHI trong lúc đang lưu không bị kết quả lưu ghi đè.
const fs = require('fs');
const src = fs.readFileSync(
  require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('không tìm thấy: ' + re);
  return m[0];
}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// --- Poll gắn mặt chờ ---
const state = {
  token: 'tok213', lastFaceEventId: 10,
  pendingFaceMemberId: 1, pendingFaceModalSeq: 1, modalSeq: 1,
  scanToastQueue: [], scanToastShowing: true,
  vietqrSettings: { bank: 'MB', account: '111' }, vietqr: null,
  dahahiSettings: { domain: 'old.example' },
};
function legacyId(v) { return Number(v) || 0; }
function cleanLegacyText(v) { return String(v ?? '').trim(); }
function faceCodeText(v) { return String(v ?? '').trim(); }
function faceCodeKey(v) { return String(v ?? '').trim().toLowerCase(); }
function faceMemberExists() { return false; }
function isKnownFaceCode() { return false; }
function faceResult(e) { return e.result; }
function trimScanToastQueue() {}
function showScanToast() {}
async function loadAll() { return true; }
let closeModalCalls = 0;
function closeModal() { closeModalCalls += 1; }
const toasts = [];
function toast(msg, err) { toasts.push([msg, err]); }
function nonnegativeInt(v) { return Math.max(Number(v) || 0, 0); }
function vietqrAccountText(v) { return String(v ?? '').replace(/\D/g, ''); }

let releaseAttach = null;
let attachMode = 'wait';
async function api(path) {
  if (path.startsWith('/api/face-events?')) {
    return [{ id: 11, member_id: null, external_member_id: 'FACE213', result: 'rejected' }];
  }
  if (path.includes('/face-code')) {
    if (attachMode === 'wait') {
      await new Promise((r) => { releaseAttach = r; });
    }
    return {};
  }
  throw new Error('api lạ: ' + path);
}
eval(grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}\n(?=\nfunction findMemberByFaceCode)/));

// --- Form cài đặt ---
const els = {
  '#vietqrBank': { value: 'MB', dataset: { version: '2', dirty: '1' } },
  '#vietqrAccount': { value: '111222333', dataset: { dirty: '1' } },
  '#vietqrName': { value: 'CLUB GYM', dataset: {} },
  '#vietqrSepay': { value: 'tok-cu', dataset: { dirty: '1' } },
};
global.$ = (sel) => els[sel] || null;
function fillVietqrForm() {
  // Như bản thật: form đang dirty thì không điền đè, version luôn cập nhật.
  const v = state.vietqrSettings || {};
  if (!els['#vietqrAccount'].dataset.dirty) els['#vietqrAccount'].value = v.account || '';
  if (v.version != null) els['#vietqrBank'].dataset.version = String(v.version);
}
let vietqrSaving = false;
let dahahiSaving = false;
let releaseVietqr = null;
let releaseDahahi = null;
const dahahiForm = {
  dataset: { version: '1', dirty: '1' },
  elements: { enabled: { checked: true } },
  _data: {
    domain: 'old.example', api_url: '', app_key: 'app213',
    secret_key: '', device_code: 'D1', poll_minutes: '10',
  },
};
global.FormData = class {
  constructor(form) { this.form = form; }
  entries() { return Object.entries(this.form._data); }
};
function renderKiosk() {
  // Như bản thật: form đang dirty thì không điền đè.
  if (!dahahiForm.dataset.dirty) {
    dahahiForm._data.domain = state.dahahiSettings.domain;
  }
}
async function apiSettings(path, opts) {
  const sent = JSON.parse(opts.body);
  if (path === '/api/settings/vietqr') {
    await new Promise((r) => { releaseVietqr = r; });
    return { bank: sent.bank, account: sent.account, account_name: sent.account_name, version: 3 };
  }
  await new Promise((r) => { releaseDahahi = r; });
  return { domain: sent.domain, app_key: sent.app_key, version: 2 };
}
// saveVietqr/saveDahahi gọi api(): trỏ sang apiSettings cho phần này
// bằng cách bọc lại sau khi eval poll (poll đã dùng api ở trên).
const realApi = api;
api = async (path, opts) => (
  path.startsWith('/api/settings/') ? apiSettings(path, opts) : realApi(path, opts));
eval(grab(/async function saveVietqr\(\) \{[\s\S]*?\n\}/));
eval(grab(/async function saveDahahi\(event\) \{[\s\S]*?\n\}/));

(async () => {
  // Poll: gắn cho A đang chờ, lễ tân đóng A mở đăng ký mặt cho B.
  const poll = pollFaceEventsOnce();
  await sleep(20);
  state.pendingFaceMemberId = 2;
  state.pendingFaceModalSeq = 2;
  state.modalSeq = 2;
  releaseAttach();
  await poll;
  check('poll cũ không xóa pending của B', () => {
    if (state.pendingFaceMemberId !== 2) {
      throw new Error('pending B bị xóa thành ' + state.pendingFaceMemberId);
    }
  });
  check('poll cũ không đóng modal của B', () => {
    if (closeModalCalls !== 0) throw new Error('closeModal bị gọi ' + closeModalCalls + ' lần');
  });

  // Guard: pending không đổi thì gắn xong vẫn xóa pending + đóng modal.
  attachMode = 'now';
  closeModalCalls = 0;
  state.lastFaceEventId = 10;
  state.pendingFaceMemberId = 1;
  state.pendingFaceModalSeq = 1;
  state.modalSeq = 1;
  await pollFaceEventsOnce();
  check('gắn mặt chờ không đổi vẫn đóng modal', () => {
    if (state.pendingFaceMemberId !== null) throw new Error('pending chưa xóa');
    if (closeModalCalls !== 1) throw new Error('closeModal gọi ' + closeModalCalls + ' lần');
  });

  // VietQR: sửa tài khoản + mã SePay trong lúc đang lưu.
  const savingVietqr = saveVietqr();
  await sleep(20);
  els['#vietqrAccount'].value = '999888777';
  els['#vietqrSepay'].value = 'tok-moi';
  releaseVietqr();
  await savingVietqr;
  check('sửa VietQR lúc đang lưu không bị ghi đè', () => {
    if (els['#vietqrAccount'].value !== '999888777') {
      throw new Error('tài khoản bị trả về ' + els['#vietqrAccount'].value);
    }
    if (els['#vietqrSepay'].value !== 'tok-moi') {
      throw new Error('mã SePay mới bị xóa');
    }
    if (!els['#vietqrAccount'].dataset.dirty) throw new Error('dirty bị xóa');
    if (String(els['#vietqrBank'].dataset.version) !== '3') {
      throw new Error('version chưa cập nhật: ' + els['#vietqrBank'].dataset.version);
    }
  });

  // Guard VietQR: không sửa lúc lưu thì xóa dirty + mã như cũ.
  els['#vietqrAccount'].value = '999888777';
  els['#vietqrSepay'].value = 'tok-moi';
  const savingVietqr2 = saveVietqr();
  await sleep(20);
  releaseVietqr();
  await savingVietqr2;
  check('lưu VietQR không sửa thêm vẫn dọn form', () => {
    if (els['#vietqrSepay'].value !== '') throw new Error('mã SePay chưa xóa');
    if (els['#vietqrAccount'].dataset.dirty) throw new Error('dirty chưa xóa');
  });

  // DAHAHI: sửa domain trong lúc đang lưu.
  const event = { preventDefault() {}, target: dahahiForm };
  const savingDahahi = saveDahahi(event);
  await sleep(20);
  dahahiForm._data.domain = 'new.example';
  releaseDahahi();
  await savingDahahi;
  check('sửa DAHAHI lúc đang lưu không bị ghi đè', () => {
    if (dahahiForm._data.domain !== 'new.example') {
      throw new Error('domain bị trả về ' + dahahiForm._data.domain);
    }
    if (!dahahiForm.dataset.dirty) throw new Error('dirty bị xóa');
    if (String(dahahiForm.dataset.version) !== '2') {
      throw new Error('version chưa cập nhật: ' + dahahiForm.dataset.version);
    }
  });

  // Guard DAHAHI: không sửa lúc lưu thì xóa dirty như cũ.
  const savingDahahi2 = saveDahahi(event);
  await sleep(20);
  releaseDahahi();
  await savingDahahi2;
  check('lưu DAHAHI không sửa thêm vẫn xóa dirty', () => {
    if (dahahiForm.dataset.dirty) throw new Error('dirty chưa xóa');
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit213 concurrency');
})().catch((e) => { console.error('FAIL', e); process.exit(1); });

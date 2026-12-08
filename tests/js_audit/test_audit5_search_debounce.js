// Vòng 5 F5: gõ tìm kiếm hội viên / lịch sử ra vào phải debounce, không gọi loadAll mỗi phím.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

function grabListener(id) {
  const line = src.split('\n').find((l) => l.includes(`$('#${id}').addEventListener('input'`));
  if (!line) throw new Error('không tìm thấy listener ' + id);
  return line;
}
const handlers = {};
const listeners = {};
global.document = {
  querySelectorAll: () => [],
};
global.$ = (sel) => listeners[sel] || (listeners[sel] = {
  addEventListener: (event, fn) => { handlers[sel] = fn; },
});
let loadAllCalls = 0;
async function loadAll() { loadAllCalls++; }
function toast() {}

// Khai báo timer như trong app.js (dòng khai báo nằm ngay trước listener).
let memberSearchTimer = null;
let checkinSearchTimer = null;
eval(grabListener('memberSearch'));
eval(grabListener('checkinSearch'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  if (!handlers['#memberSearch'] || !handlers['#checkinSearch']) throw new Error('thiếu handler tìm kiếm');
  // Gõ 6 ký tự liên tiếp, mỗi lần cách 50ms (nhanh hơn debounce).
  for (let i = 0; i < 6; i++) { handlers['#memberSearch'](); await sleep(50); }
  if (loadAllCalls !== 0) throw new Error('gõ chưa xong đã gọi loadAll ' + loadAllCalls + ' lần (chưa debounce)');
  await sleep(700);
  if (loadAllCalls !== 1) throw new Error('sau khi gõ xong phải gọi loadAll đúng 1 lần, thực tế ' + loadAllCalls);
  for (let i = 0; i < 4; i++) { handlers['#checkinSearch'](); await sleep(50); }
  await sleep(700);
  if (loadAllCalls !== 2) throw new Error('tìm lịch sử ra vào phải debounce về 1 lần gọi, thực tế ' + loadAllCalls);
  console.log('F5 OK: tìm kiếm debounce, gõ nhiều phím chỉ tải lại 1 lần');
  process.exit(0);
})().catch((e) => { console.error('F5 FAIL:', e.message); process.exit(1); });

// Vòng 237 — vé ngày: giá đổi ở quầy kia làm lưu giá/bán vé lỗi
// version/giá cũ thì phải tải lại dữ liệu để thử lại được (không
// kẹt lỗi cũ tới khi tải lại trang); khách đã có vé hôm nay không
// hiện nút Bán vé gây lỗi trùng vé.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function fn(name) {
  const i = src.indexOf(`function ${name}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k += 1) {
    if (src[k] === '{') depth += 1;
    if (src[k] === '}') { depth -= 1; if (!depth) return src.slice(i, k + 1); }
  }
  throw new Error(name);
}
function asyncFn(name) {
  const i = src.indexOf(`async function ${name}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k += 1) {
    if (src[k] === '{') depth += 1;
    if (src[k] === '}') { depth -= 1; if (!depth) return src.slice(i, k + 1); }
  }
  throw new Error(name);
}

// Nút Bán vé ở dòng khách tiềm năng tắt khi đã có vé hôm nay.
check('lead sell disabled today',
  /has_ticket_today[\s\S]{0,200}disabled/.test(
    src.slice(src.indexOf('dayTicketLeadsTable'),
      src.indexOf('async function saveDayTicketPrice'))), true);

(async () => {
  // Lưu giá lỗi version: tải lại dữ liệu (version mới) rồi mới báo.
  let loadAllCalls = 0;
  const toasts = [];
  const priceInput = { value: '60.000', dataset: { dirty: '1' } };
  global.state = { token: 't', dayTickets: { version: 1, price_vnd: 50000 } };
  global.$ = () => priceInput;
  global.moneyDigits = (v) => String(v).replace(/\D/g, '');
  global.nonnegativeInt = (v) => Math.max(0, Number(v) || 0);
  global.runActionOnce = async (_k, f) => f();
  global.api = async () => { throw new Error('version cũ'); };
  global.loadAll = async () => { loadAllCalls += 1; };
  global.reloadAfterAction = async () => {};
  global.toast = (msg, err) => toasts.push([msg, err]);
  eval(asyncFn('saveDayTicketPrice'));
  await saveDayTicketPrice();
  check('price save error reloads', loadAllCalls, 1);
  check('price save error toasts', toasts.length, 1);
  check('typed price kept dirty', priceInput.dataset.dirty, '1');

  if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
  console.log('OK audit237 day ticket');
})();

// Vòng 252 — đồng thời: hai lượt dò hình trực tiếp chồng nhau trong
// cùng modal, lượt cũ về sau không được ghi đè lượt mới/tạo interval mồ côi.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');

function grab(name) {
  const start = src.indexOf(`function ${name}(`);
  const asyncStart = src.indexOf(`async function ${name}(`);
  const from = asyncStart >= 0 && (start < 0 || asyncStart < start)
    ? asyncStart : start;
  if (from < 0) throw new Error(`missing ${name}`);
  let depth = 0;
  let seen = false;
  for (let i = src.indexOf('{', from); i < src.length; i += 1) {
    if (src[i] === '{') { depth += 1; seen = true; }
    if (src[i] === '}') depth -= 1;
    if (seen && depth === 0) return src.slice(from, i + 1);
  }
  throw new Error(`unterminated ${name}`);
}

function fakeEl() {
  const classes = new Set(['hidden']);
  return {
    textContent: '',
    src: '',
    classList: {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      contains: (name) => classes.has(name),
    },
    _classes: classes,
  };
}

const els = {
  '.scanner-enroll': fakeEl(),
  '#scannerLiveImg': fakeEl(),
  '#scannerLiveBadge': fakeEl(),
  '#scannerLiveStatus': fakeEl(),
  '#scannerLiveActions': fakeEl(),
};
global.document = { querySelector: (selector) => els[selector] || null };
global.state = { modalSeq: 7, scannerLive: null };

const intervals = [];
const cleared = [];
global.setInterval = (fn, ms) => {
  const id = intervals.length + 1;
  intervals.push({ id, fn, ms });
  return id;
};
global.clearInterval = (id) => cleared.push(id);

let resolveFirst;
let resolveSecond;
let calls = 0;
global.api = () => {
  calls += 1;
  return new Promise((resolve) => {
    if (calls === 1) resolveFirst = resolve;
    else resolveSecond = resolve;
  });
};

eval([
  grab('stopScannerLive'),
  grab('scannerLiveEls'),
  grab('showScannerLiveUnsupported'),
  grab('refreshScannerLiveFrame'),
  grab('startScannerLive'),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

(async () => {
  const first = startScannerLive();
  const second = startScannerLive(true);
  // Lượt cũ về trước nói chưa cấp hình; lượt mới về sau nói có hình.
  resolveFirst({ supported: false, note: 'Máy chưa cấp hình trực tiếp qua LAN.' });
  await first;
  resolveSecond({ supported: true, kind: 'snapshot' });
  await second;

  check('newest supported result kept', state.scannerLive?.mode, 'live');
  check('newest live result creates one interval', intervals.length, 1);
  check('newest live result shows img',
    els['#scannerLiveImg']._classes.has('hidden'), false);
  check('newest live result hides actions',
    els['#scannerLiveActions']._classes.has('hidden'), true);

  if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
  console.log('OK audit252 scanner live race');
})().catch((error) => { console.error(error); process.exit(1); });

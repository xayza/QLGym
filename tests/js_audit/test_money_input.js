// Ô giá data-money: gõ từng phím 400000 hiện đúng 400.000, con trỏ
// không nhảy làm chèn số (400000 thành 440000); máy quét LAN đã kết
// nối thì Thêm hội viên chờ quét máy DAH-1017, không mở camera laptop.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v)) || 0, 0);
eval(['cleanLegacyText', 'moneyDigits', 'formatMoneyInput']
  .map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

// Ô giả lập trình duyệt: gán value thì con trỏ nhảy cuối ô, gõ phím
// chèn tại con trỏ rồi bắn input -> formatMoneyInput.
function fakeInput(initial = '') {
  return {
    _value: initial,
    selectionStart: initial.length,
    get value() { return this._value; },
    set value(v) { this._value = v; this.selectionStart = v.length; },
    setSelectionRange(a) { this.selectionStart = a; },
    type(text) {
      for (const ch of text) {
        const at = this.selectionStart;
        this._value = this._value.slice(0, at) + ch + this._value.slice(at);
        this.selectionStart = at + 1;
        formatMoneyInput(this);
      }
    },
  };
}

for (const start of ['', '0']) {
  const input = fakeInput(start);
  if (start) { input.selectionStart = 0; input._value = ''; } // focus chọn hết rồi gõ thay
  input.type('400000');
  check(`type 400000 from ${JSON.stringify(start)}`, input.value, '400.000');
  check('digits 400000', moneyDigits(input.value), '400000');
}
// Gõ tiếp ở giữa số đã định dạng: con trỏ giữ theo chữ số.
const mid = fakeInput('400.000');
mid.selectionStart = 1;
mid.type('5');
check('insert middle keeps digits order', mid.value, '4.500.000');
// Xóa dần không nhân đôi số.
const del = fakeInput('400.000');
del.selectionStart = del.value.length;
del._value = del._value.slice(0, -1); del.selectionStart -= 1;
formatMoneyInput(del);
check('backspace', del.value, '40.000');

// Máy quét LAN: modal chờ quét, không getUserMedia trên đường này.
check('lan enroll modal exists', src.includes('function showLanEnroll()'), true);
check('lan enroll waits poll', src.includes('pendingNewMemberFaceSeq = state.modalSeq'), true);
check('newMember lan branch', /function newMember\(\) \{[\s\S]*?lanScannerConnected\(\)\) \{ showLanEnroll\(\); return; \}/.test(src), true);
check('camera guard lan', /async function showCameraEnroll\(\) \{\s*\n\s*if \(lanScannerConnected\(\)\) \{ showLanEnroll\(\); return; \}/.test(src), true);
check('lan modal manual button', src.includes('onclick="skipCameraEnroll()">Nhập tay</button>'), true);
const lanFn = src.match(/function showLanEnroll\(\) \{[\s\S]*?\n\}/)[0];
check('lan modal no camera', lanFn.includes('getUserMedia'), false);

if (failed) process.exit(1);
console.log('money input + lan enroll OK');

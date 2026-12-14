// Vòng 251 — VietQR: ô mã ngân hàng có gợi ý mã ngân hàng phổ biến
// (MB, VCB, TCB...) tránh gõ sai mã làm QR không sinh được.
const fs = require('fs');
const path = require('path');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('bank input has datalist', /id="vietqrBank"[^>]*list="vietqrBanks"/.test(html), true);
for (const code of ['MB', 'VCB', 'TCB', 'BIDV', 'ACB', 'VPB', 'TPB', 'STB']) {
  check(`bank ${code} suggested`, html.includes(`<option value="${code}">`), true);
}
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit251 vietqr banks');

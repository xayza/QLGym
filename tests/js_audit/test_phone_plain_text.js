// SĐT chữ thường, không link tel:, không nút Gọi (Sếp chốt 2026-12-14)
const fs=require('fs');const s=fs.readFileSync('app/static/app.js','utf8');
if(s.includes('href="tel:')||s.includes('phone-link')){console.error('FAIL tel link remains');process.exit(1)}
console.log('PASS phone plain text');

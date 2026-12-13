// Vòng 146: enabled/secret_set đời cũ "enabled"/"active"/chữ số
// Ả Rập hiện đúng đã bật/đã lưu như server, không tick tắt oan.
const fs = require("fs");
const assert = require("assert");
const src = fs.readFileSync(
  require("path").resolve(__dirname, "../../app/static/app.js"), "utf8");
function grab(name) {
  let start = src.indexOf(`function ${name}(`);
  if (src.slice(start - 6, start) === "async ") start -= 6;
  assert.ok(start >= 0, `missing ${name}`);
  let depth = 0;
  for (let i = src.indexOf("{", start); i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) {
      return src.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed ${name}`);
}

eval([grab("cleanLegacyText"), grab("cleanLegacyKey"), grab("memberStatusValue"), grab("cleanLegacyKey"), grab("memberStatusValue")].join('\n'));
eval(grab("legacyBool"));

for (const value of ["enabled", "active", "٢", "2.0", "true"]) {
  assert.strictEqual(legacyBool(value), true,
    `legacyBool(${value}) phải là đã bật như server`);
}
for (const value of ["disabled", "inactive", "٠", "false", ""]) {
  assert.strictEqual(legacyBool(value), false,
    `legacyBool(${value}) phải là đã tắt`);
}
console.log("audit146 dahahi enabled ok");

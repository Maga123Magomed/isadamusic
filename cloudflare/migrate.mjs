// Переносит библиотеку из sent_cache.json (бот на компьютере) в migrate.sql для D1, с очисткой названий.
import fs from "fs";
import { cleanMeta } from "./src/clean.js";
const normTokens = (s) => String(s || "").toLowerCase().replace(/ё/g, "е").split(/[^\p{L}\p{N}_]+/u).filter(Boolean);
const q = (s) => s == null ? "NULL" : `'${String(s).replace(/'/g, "''")}'`;
const cache = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const rows = [];
for (const [key, v] of Object.entries(cache)) {
  if (!v.file_id) continue;
  const c = cleanMeta(v.title, v.performer);
  const name = normTokens(`${c.performer} ${c.title}`).join(" ");
  rows.push(`(${q(key)},${q(v.file_id)},${q(c.title)},${q(c.performer)},${q(name)},${c.dirty ? 1 : 0},${v.ts || 0})`);
}
let sql = "";
for (let i = 0; i < rows.length; i += 200) {
  sql += "INSERT OR IGNORE INTO tracks (key,file_id,title,performer,name,dirty,ts) VALUES\n" + rows.slice(i, i + 200).join(",\n") + ";\n";
}
fs.writeFileSync("migrate.sql", sql);
console.log("треков:", rows.length);

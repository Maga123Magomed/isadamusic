// Очистка названий от рекламы каналов: «@VIP UZB MUZ», «@VIPUZBMUZ», ссылки и т.п.

const URLS = /(https?:\/\/\S+|t\.me\/\S+|vk\.com\/\S+|www\.\S+)/gi;
// @handle и идущие за ним «капсом» слова: «@VIP UZB MUZ»
const HANDLE = /@[\p{L}\p{N}_.]+(?:\s+[A-Z0-9]{2,}(?=\s|$|[|\-–—)\]]))*/gu;
const EMPTY_BRACKETS = /[\(\[]\s*[\)\]]/g;
const EDGE_JUNK = /^[\s|•·:,;\-–—_]+|[\s|•·:,;\-–—_]+$/g;
const DASH = /^(.+?)\s*[-–—]+\s+(.+)$|^(.+?)\s+[-–—]+\s*(.+)$/;

function strip(s) {
  return String(s || "")
    .replace(URLS, " ")
    .replace(HANDLE, " ")
    .replace(EMPTY_BRACKETS, " ")
    .replace(/\s{2,}/g, " ")
    .replace(EDGE_JUNK, "")
    .trim();
}

export function cleanMeta(title, performer) {
  const t0 = String(title || ""), p0 = String(performer || "");
  let t = strip(t0);
  // исполнитель целиком из рекламы (начинается с @ или ссылки) — выбрасываем
  let p = /^\s*(@|https?:|t\.me)/i.test(p0) ? "" : strip(p0);

  // «Баста- В городской суете» → исполнитель «Баста», название «В городской суете»
  if (!p) {
    const m = t.match(DASH);
    if (m) {
      p = (m[1] || m[3]).trim();
      t = (m[2] || m[4]).trim();
    }
  } else {
    // «Баста - В городской суете» при исполнителе «Баста» → убираем повтор
    const m = t.match(DASH);
    if (m && (m[1] || m[3]).trim().toLowerCase() === p.toLowerCase()) t = (m[2] || m[4]).trim();
  }
  t = t || p || "Без названия";
  // «грязный» — если в самом файле Telegram остались реклама/ссылки (а не просто лишние пробелы)
  const ws = (s) => s.replace(/\s+/g, " ").trim();
  const dirty = /@[\p{L}\p{N}_]|https?:|t\.me\//iu.test(t0 + " " + p0) && (ws(t) !== ws(t0) || ws(p) !== ws(p0));
  return { title: t, performer: p, dirty };
}

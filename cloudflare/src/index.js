// 🎀 Isada Music Bot — версия для Cloudflare Workers (бесплатно, 24/7, без компьютера).
//
// - Поиск: сначала библиотека (база D1), затем YouTube — общий список из 5 песен.
// - Скачивание: сервис YouTube Info & Download API (RapidAPI) готовит файл,
//   Telegram сам забирает его по ссылке. Готовый трек кладётся в канал-хранилище
//   и дальше приходит мгновенно по file_id.
// - Всё, что попадает в канал-хранилище (пересылка из других каналов), — в библиотеку.

import { cleanMeta } from "./clean.js";

const RESULTS = 5;
const PREFETCH = 3; // сколько верхних найденных песен заранее скачивать в библиотеку
const MAX_DURATION = 20 * 60;
const NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣"];
const LINE = "┈┈┈┈┈┈┈ ♡ ┈┈┈┈┈┈┈";
const FOOTER = "<i>🎀 специально для Исады</i>";
const RAPID_HOST = "youtube-info-download-api.p.rapidapi.com";
const YT_ID_RE = /(?:v=|youtu\.be\/|shorts\/|embed\/|live\/)([A-Za-z0-9_-]{11})/;
const URL_RE = /https?:\/\/\S+/;
const NOISE = new Set(("official video audio music clip lyric lyrics lyricvideo visualizer hd hq 4k mv " +
  "премьера клип клипа официальный официальное видео аудио текст песни трек feat ft prod topic vevo").split(" "));

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (req.method === "POST" && url.pathname === "/tg") {
      if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const update = await req.json();
      ctx.waitUntil(handleUpdate(update, env).catch((e) => console.log("update error", e.stack || e)));
      return new Response("ok");
    }
    return new Response("🎀 Isada Music Bot работает");
  },

  // раз в минуту доделываем загрузки, которые не успели за один запрос
  async scheduled(event, env, ctx) {
    ctx.waitUntil(processPendingJobs(env));
  },
};

// ---------------- Telegram ----------------

async function tg(env, method, params) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(params),
  });
  const j = await r.json();
  if (!j.ok) throw new Error(`${method}: ${j.description}`);
  return j.result;
}

async function tgForm(env, method, form) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, { method: "POST", body: form });
  const j = await r.json();
  if (!j.ok) throw new Error(`${method}: ${j.description}`);
  return j.result;
}

const send = (env, chat_id, text, extra = {}) =>
  tg(env, "sendMessage", { chat_id, text, parse_mode: "HTML", link_preview_options: { is_disabled: true }, ...extra });

const edit = (env, chat_id, message_id, text, extra = {}) =>
  tg(env, "editMessageText", { chat_id, message_id, text, parse_mode: "HTML",
    link_preview_options: { is_disabled: true }, ...extra }).catch(() => {});

const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function caption(title, performer) {
  let c = `🎶 <b>${esc(title)}</b>\n`;
  if (performer) c += `🎤 ${esc(performer)}\n`;
  return (c + `\n${FOOTER}`).slice(0, 1024);
}

// ---------------- текст ----------------

const normTokens = (s) => String(s || "").toLowerCase().replace(/ё/g, "е").split(/[^\p{L}\p{N}_]+/u).filter(Boolean);
const normName = (performer, title) => normTokens(`${performer} ${title}`).join(" ");

function fmtDuration(sec) {
  if (!sec) return "";
  sec = Math.round(sec);
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

function parseDuration(text) {
  if (!text) return null;
  return text.split(":").reduce((a, p) => a * 60 + Number(p), 0);
}

// «ARTIK & ASTI - Девочка танцуй (Official Video)» → исполнитель + название
function splitTitle(raw, channel) {
  let t = String(raw || "").replace(/\s*[\(\[][^\)\]]*(official|video|audio|lyric|клип|премьера|текст|mv|hd|4k)[^\)\]]*[\)\]]/gi, "").trim();
  const m = t.match(/^(.+?)\s+[-–—]+\s+(.+)$/);
  if (m) return { performer: m[1].trim(), title: m[2].trim() };
  return { performer: String(channel || "").replace(/\s*-\s*Topic$/i, "").trim(), title: t || "audio" };
}

// ---------------- библиотека (D1) ----------------

async function libSearch(env, query, limit = RESULTS) {
  const q = normTokens(query);
  if (!q.length) return [];
  const where = q.map(() => "name LIKE ?").join(" AND ");
  const { results } = await env.DB.prepare(
    `SELECT id, key, file_id, title, performer, duration, name, ts FROM tracks WHERE ${where} ORDER BY ts DESC LIMIT 100`
  ).bind(...q.map((t) => `%${t}%`)).all();
  const found = [];
  for (const r of results) {
    const hay = r.name.split(" ");
    if (!q.every((t) => hay.some((h) => h.startsWith(t)))) continue;
    const exact = q.filter((t) => hay.includes(t)).length;
    found.push([exact, r.ts, r]);
  }
  found.sort((a, b) => b[0] - a[0] || b[1] - a[1]);
  return found.slice(0, limit).map((x) => x[2]);
}

async function getTrack(env, key) {
  return env.DB.prepare("SELECT * FROM tracks WHERE key = ?").bind(key).first();
}

async function saveTrack(env, { key, file_id, title, performer, duration, dirty = 0 }) {
  const name = normName(performer, title);
  await env.DB.prepare(
    `INSERT INTO tracks (key, file_id, title, performer, name, duration, dirty, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(key) DO UPDATE SET file_id = excluded.file_id, dirty = excluded.dirty`
  ).bind(key, file_id, title, performer || "", name, duration || null, dirty ? 1 : 0,
         Math.floor(Date.now() / 1000)).run();
}

async function indexAudio(env, msg) {
  const a = msg.audio;
  const raw = a.title || (a.file_name ? a.file_name.replace(/\.[^.]+$/, "") : "") || "Без названия";
  const { title, performer, dirty } = cleanMeta(raw, a.performer || "");
  const name = normName(performer, title);
  if (name) {
    const dup = await env.DB.prepare("SELECT 1 FROM tracks WHERE name = ? LIMIT 1").bind(name).first();
    if (dup) return;
  }
  await saveTrack(env, { key: `tg:${a.file_unique_id}`, file_id: a.file_id, title, performer,
                         duration: a.duration, dirty });
}

// ---------------- поиск на YouTube ----------------

async function ytSearch(env, query) {
  const q = normTokens(query).join(" ");
  const cached = await env.DB.prepare("SELECT data, ts FROM search_cache WHERE q = ?").bind(q).first();
  if (cached && Date.now() / 1000 - cached.ts < 6 * 3600) return JSON.parse(cached.data);

  const r = await fetch("https://www.youtube.com/youtubei/v1/search?prettyPrint=false", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      context: { client: { clientName: "WEB", clientVersion: "2.20251201.01.00", hl: "ru", gl: "RU" } },
      query,
      params: "EgIQAQ==", // только видео
    }),
  });
  const data = await r.json();
  const out = [];
  (function walk(o) {
    if (!o || typeof o !== "object" || out.length >= RESULTS * 2) return;
    if (o.videoRenderer) {
      const v = o.videoRenderer;
      const duration = parseDuration(v.lengthText?.simpleText);
      if (v.videoId && duration && duration <= MAX_DURATION) {
        out.push({
          vid: v.videoId,
          title: (v.title?.runs || []).map((x) => x.text).join(""),
          uploader: v.ownerText?.runs?.[0]?.text || "",
          duration,
        });
      }
      return;
    }
    for (const k in o) walk(o[k]);
  })(data);

  await env.DB.prepare("INSERT OR REPLACE INTO search_cache (q, data, ts) VALUES (?, ?, ?)")
    .bind(q, JSON.stringify(out), Math.floor(Date.now() / 1000)).run();
  return out;
}

// Только музыка: каталог Deezer (чистые исполнитель/название/длительность/обложка)
async function deezerSearch(env, query) {
  const q = "dz " + normTokens(query).join(" ");
  const cached = await env.DB.prepare("SELECT data, ts FROM search_cache WHERE q = ?").bind(q).first();
  if (cached && Date.now() / 1000 - cached.ts < 6 * 3600) return JSON.parse(cached.data);
  const r = await fetch(`https://api.deezer.com/search?limit=15&q=${encodeURIComponent(query)}`);
  const data = await r.json();
  const out = [], seen = new Set();
  for (const t of data.data || []) {
    const name = normName(t.artist?.name, t.title);
    if (!name || seen.has(name) || !t.duration || t.duration > MAX_DURATION) continue;
    seen.add(name);
    out.push({ dz: t.id, title: t.title, performer: t.artist?.name || "", duration: t.duration,
               cover: t.album?.cover_medium || null, name });
  }
  await env.DB.prepare("INSERT OR REPLACE INTO search_cache (q, data, ts) VALUES (?, ?, ?)")
    .bind(q, JSON.stringify(out), Math.floor(Date.now() / 1000)).run();
  return out;
}

const BAD_VERSIONS = /\b(live|cover|karaoke|караоке|remix|ремикс|кавер|instrumental|минус|8d|slowed|sped|speed up|nightcore|reverb|tiktok|1 hour|1 час)\b/i;

// Находит на YouTube видео с этой песней (по исполнителю, названию и длительности)
async function ytFind(env, performer, title, duration) {
  const results = await ytSearch(env, `${performer} - ${title}`);
  const wanted = BAD_VERSIONS.test(title);
  const pTok = normTokens(performer), tTok = normTokens(title);
  let best = null, bestScore = -1e9;
  results.forEach((r, i) => {
    const hay = new Set([...normTokens(r.title), ...normTokens(r.uploader)]);
    let score = -i * 2;
    score += tTok.filter((t) => hay.has(t)).length * 5;
    score += pTok.filter((t) => hay.has(t)).length * 3;
    if (duration && r.duration) score -= Math.min(30, Math.abs(r.duration - duration)) / 2;
    if (!wanted && BAD_VERSIONS.test(r.title)) score -= 25;
    if (/ - topic$/i.test(r.uploader)) score += 6;
    if (score > bestScore) { bestScore = score; best = r; }
  });
  return best;
}

function isSameTrack(r, libNames) {
  const yt = new Set([...normTokens(r.title), ...normTokens(r.uploader)]);
  const ytTitle = normTokens(r.title).filter((t) => !/^\d+$/.test(t) && !NOISE.has(t));
  for (const n of libNames) {
    const lib = n.split(" ").filter(Boolean);
    if (lib.length && lib.every((t) => yt.has(t)) && ytTitle.every((t) => lib.includes(t))) return true;
  }
  return false;
}

// ---------------- обработка сообщений ----------------

async function handleUpdate(u, env) {
  if (u.channel_post) {
    if (u.channel_post.audio && String(u.channel_post.chat.id) === env.STORAGE_CHAT_ID) {
      await indexAudio(env, u.channel_post);
    }
    return;
  }
  if (u.callback_query) return handleCallback(u.callback_query, env);
  const m = u.message;
  if (!m || m.chat.type !== "private") return;

  if (m.audio) {
    const sent = await tg(env, "sendAudio", { chat_id: env.STORAGE_CHAT_ID, audio: m.audio.file_id,
      disable_notification: true });
    await indexAudio(env, sent);
    return send(env, m.chat.id, "💾 Сохранила в библиотеку — теперь этот трек будет находиться мгновенно ⚡");
  }
  const text = (m.text || "").trim();
  if (!text) return;
  if (text.startsWith("/start")) return cmdStart(env, m);
  if (text.startsWith("/help")) return cmdHelp(env, m);
  if (text.startsWith("/library")) return cmdLibrary(env, m);
  if (text.startsWith("/")) return;

  const link = text.match(URL_RE);
  if (link) return requestTrack(env, m.chat.id, link[0]);
  return searchAndShow(env, m.chat.id, text);
}

async function cmdStart(env, m) {
  const name = esc(m.from?.first_name || "солнышко");
  return send(env, m.chat.id,
    `🌸 <b>Привет, ${name}!</b> 🌸\n${LINE}\nЭто твой личный музыкальный бот 💗\n` +
    `<b>🎀 Специально для Исады 🎀</b>\n${LINE}\n\n✨ <b>Как пользоваться:</b>\n\n` +
    "🔎 Напиши <b>название песни</b> или исполнителя —\n     я покажу варианты, а ты выберешь нужный\n\n" +
    "🔗 Или пришли <b>ссылку</b> на трек\n     <i>(YouTube, YouTube Music…)</i> —\n     и я сразу пришлю его 🎧\n\n" +
    "Приятного прослушивания 💕");
}

async function cmdHelp(env, m) {
  return send(env, m.chat.id,
    `💡 <b>Подсказка</b>\n${LINE}\n🎵 <code>Miyagi Captain</code> — поиск по названию\n` +
    `🔗 <code>https://youtu.be/...</code> — скачать по ссылке\n\nТреки до 20 минут 🌷\n\n${FOOTER}`);
}

async function cmdLibrary(env, m) {
  const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM tracks").first();
  return send(env, m.chat.id,
    `📚 <b>Библиотека</b>\n${LINE}\nТреков, которые приходят мгновенно: <b>${row.n}</b>\n\n${FOOTER}`);
}

function render(query, items) {
  const buttons = [], lines = [];
  items.slice(0, RESULTS).forEach((r, i) => {
    const dur = r.duration ? ` · ${fmtDuration(r.duration)}` : "";
    let label = r.performer ? `${NUM[i]} ${r.performer} — ${r.title}` : `${NUM[i]} ${r.title}`;
    if (label.length > 52) label = label.slice(0, 51) + "…";
    const cb = r.lib ? `t:${r.id}` : r.dz ? `z:${r.dz}` : `d:${r.vid}`;
    buttons.push([{ text: label + dur, callback_data: cb }]);
    const who = r.performer || r.uploader;
    const code = r.duration ? `  <code>${fmtDuration(r.duration)}</code>` : "";
    lines.push(`${NUM[i]} <b>${esc(r.title)}</b>${who ? ` — <i>${esc(who)}</i>` : ""}${code}`);
  });
  const text = `🎀 <b>Нашла для тебя по запросу «${esc(query)}»:</b>\n${LINE}\n\n` +
    lines.join("\n\n") + `\n\n${LINE}\n💗 <i>Выбери трек кнопкой ниже</i>`;
  return { text, reply_markup: { inline_keyboard: buttons } };
}

async function searchAndShow(env, chatId, query) {
  const lib = (await libSearch(env, query)).map((r) => ({ ...r, lib: true }));
  let status;
  if (lib.length) {
    const v = render(query, lib);
    status = await send(env, chatId, v.text, { reply_markup: v.reply_markup });
  } else {
    status = await send(env, chatId, `🔎 <i>Ищу для тебя «${esc(query)}»...</i> ✨`);
  }

  const items = [...lib];
  const keys = new Set(lib.map((r) => r.key));
  const names = new Set(lib.map((r) => r.name));
  if (items.length < RESULTS) {
    let dz = [];
    try { dz = await deezerSearch(env, query); } catch (e) { console.log("deezer", e); }
    for (const r of dz) {
      if (items.length >= RESULTS) break;
      if (keys.has(`dz:${r.dz}`) || names.has(r.name)) continue;
      keys.add(`dz:${r.dz}`); names.add(r.name);
      items.push(r);
    }
  }
  if (!items.length) {
    // в каталоге песен ничего — ищем на YouTube (только ролики 1–10 минут)
    let yt = [];
    try { yt = await ytSearch(env, query); } catch (e) { console.log("yt search", e); }
    for (const r of yt) {
      if (items.length >= RESULTS) break;
      if (r.duration < 60 || r.duration > 600) continue;
      items.push({ ...r, ...splitTitle(r.title, r.uploader) });
    }
  }
  if (!items.length) {
    return edit(env, chatId, status.message_id,
      `🙈 По запросу «${esc(query)}» ничего не нашлось...\nПопробуй написать по-другому 💭`);
  }
  if (items.length > lib.length) {
    const v = render(query, items);
    await edit(env, chatId, status.message_id, v.text, { reply_markup: v.reply_markup });
  }
  // пока она выбирает — заранее качаем верхние песни, чтобы по нажатию они пришли сразу
  await prefetchAll(env, items.filter((r) => !r.lib).slice(0, PREFETCH));
}

async function prefetchAll(env, list) {
  await Promise.all(list.map(async (r) => {
    try {
      const key = r.dz ? `dz:${r.dz}` : `yt:${r.vid}`;
      if (await getTrack(env, key)) return;
      if (await env.DB.prepare("SELECT 1 FROM jobs WHERE key = ? AND state IN ('pending','sending')").bind(key).first()) return;
      let vid = r.vid;
      if (r.dz) {
        const yt = await ytFind(env, r.performer, r.title, r.duration);
        if (!yt) return;
        vid = yt.vid;
      }
      const job = await insertJob(env, 0, null, { src: `https://www.youtube.com/watch?v=${vid}`, key,
        title: r.title || null, performer: r.performer || null, duration: r.duration || null,
        thumb: r.cover || `https://i.ytimg.com/vi/${vid}/mqdefault.jpg` });
      await runJob(env, job, 20000, 2500);
    } catch (e) { console.log("prefetch", e.message); }
  }));
}

async function handleCallback(cq, env) {
  const chatId = cq.message?.chat?.id;
  const data = cq.data || "";
  if (data.startsWith("t:")) {
    const row = await env.DB.prepare("SELECT * FROM tracks WHERE id = ?").bind(Number(data.slice(2))).first();
    await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: row ? `🎧 ${row.title.slice(0, 50)}` : "" });
    if (row) return sendCached(env, chatId, row);
    return;
  }
  if (data.startsWith("z:")) {
    await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: "🎧 Секундочку..." });
    return requestDeezer(env, chatId, data.slice(2));
  }
  if (data.startsWith("d:")) {
    await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: "🎧 Секундочку..." });
    return requestTrack(env, chatId, `https://www.youtube.com/watch?v=${data.slice(2)}`);
  }
  return tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: "Запрос устарел, поищи ещё раз 💕" });
}

async function sendCached(env, chatId, row) {
  if (row.dirty) {
    try { row = await reuploadClean(env, row); } catch (e) { console.log("reupload", e.message); }
  }
  return tg(env, "sendAudio", { chat_id: chatId, audio: row.file_id, caption: caption(row.title, row.performer),
    parse_mode: "HTML" });
}

// В самом файле осталась реклама в названии — один раз перезаливаем его с чистыми данными
async function reuploadClean(env, row) {
  const f = await tg(env, "getFile", { file_id: row.file_id });
  const r = await fetch(`https://api.telegram.org/file/bot${env.BOT_TOKEN}/${f.file_path}`);
  if (!r.ok) throw new Error(`getFile http ${r.status}`);
  const ext = (f.file_path.match(/\.\w+$/) || [".mp3"])[0];
  const form = new FormData();
  form.append("chat_id", env.STORAGE_CHAT_ID);
  form.append("title", row.title.slice(0, 64));
  if (row.performer) form.append("performer", row.performer.slice(0, 64));
  if (row.duration) form.append("duration", String(row.duration));
  form.append("disable_notification", "true");
  form.append("audio", new Blob([await r.arrayBuffer()]), `${row.performer ? row.performer + " - " : ""}${row.title}${ext}`);
  const sent = await tgForm(env, "sendAudio", form);
  await env.DB.prepare("UPDATE tracks SET file_id = ?, dirty = 0 WHERE id = ?").bind(sent.audio.file_id, row.id).run();
  return { ...row, file_id: sent.audio.file_id, dirty: 0 };
}

// ---------------- скачивание ----------------

function trackKey(url) {
  const m = url.match(YT_ID_RE);
  return m ? `yt:${m[1]}` : url.split("#")[0];
}

async function requestTrack(env, chatId, url) {
  const key = trackKey(url);
  const row = await getTrack(env, key);
  if (row) {
    try { return await sendCached(env, chatId, row); } catch (e) { console.log("stale file_id", key); }
  }
  const m = url.match(YT_ID_RE);
  const src = m ? `https://www.youtube.com/watch?v=${m[1]}` : url;
  return startJob(env, chatId, { src, key, thumb: m ? `https://i.ytimg.com/vi/${m[1]}/mqdefault.jpg` : null });
}

async function requestDeezer(env, chatId, dzId) {
  const key = `dz:${dzId}`;
  const row = await getTrack(env, key);
  if (row) {
    try { return await sendCached(env, chatId, row); } catch (e) { console.log("stale file_id", key); }
  }
  const status = await send(env, chatId, "💿 <i>Ищу и скачиваю твой трек...</i> 🎧");
  if (await attachJob(env, chatId, key, status.message_id)) return;
  const t = await (await fetch(`https://api.deezer.com/track/${dzId}`)).json();
  const performer = t.artist?.name || "", title = t.title || "audio";
  // уже есть в библиотеке под тем же названием?
  const same = await env.DB.prepare("SELECT * FROM tracks WHERE name = ? LIMIT 1").bind(normName(performer, title)).first();
  if (same) {
    await tg(env, "deleteMessage", { chat_id: chatId, message_id: status.message_id }).catch(() => {});
    return sendCached(env, chatId, same);
  }
  const yt = await ytFind(env, performer, title, t.duration);
  if (!yt) {
    return edit(env, chatId, status.message_id, "🥺 Не нашла эту песню для скачивания...\nПопробуй другой вариант 💕");
  }
  return startJob(env, chatId, { src: `https://www.youtube.com/watch?v=${yt.vid}`, key, title, performer,
    duration: t.duration, thumb: t.album?.cover_medium || `https://i.ytimg.com/vi/${yt.vid}/mqdefault.jpg`,
    statusMsg: status.message_id });
}

async function startJob(env, chatId, spec) {
  let statusMsg = spec.statusMsg;
  if (!statusMsg) statusMsg = (await send(env, chatId, "💿 <i>Скачиваю твой трек...</i> 🎧")).message_id;
  if (await attachJob(env, chatId, spec.key, statusMsg)) return;
  const job = await insertJob(env, chatId, statusMsg, spec);
  await runJob(env, job, 25000);
}

async function insertJob(env, chatId, statusMsg, { src, key, title = null, performer = null, duration = null, thumb = null }) {
  return env.DB.prepare(
    `INSERT INTO jobs (chat_id, status_msg, src, key, title, performer, duration, thumb, created)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`
  ).bind(chatId, statusMsg, src, key, title, performer, duration, thumb, Math.floor(Date.now() / 1000)).first();
}

// Трек уже качается заранее? Привязываем её чат к этой загрузке; если он уже готов — сразу отправляем.
async function attachJob(env, chatId, key, statusMsg) {
  const job = await env.DB.prepare(
    "UPDATE jobs SET chat_id = ?, status_msg = ? WHERE key = ? AND state IN ('pending','sending') RETURNING *"
  ).bind(chatId, statusMsg, key).first();
  if (job) {
    if (job.state === "pending") await runJob(env, job, 25000);
    return true;
  }
  const row = await getTrack(env, key);
  if (!row) return false;
  await tg(env, "deleteMessage", { chat_id: chatId, message_id: statusMsg }).catch(() => {});
  await sendCached(env, chatId, row);
  return true;
}

async function rapid(env, path) {
  const r = await fetch(`https://${RAPID_HOST}${path}`, {
    headers: { "x-rapidapi-key": env.RAPIDAPI_KEY, "x-rapidapi-host": RAPID_HOST },
  });
  return r.json();
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Запускает/продолжает загрузку. budgetMs — сколько ждать сейчас; не успели — доделает крон.
async function runJob(env, job, budgetMs, pollMs = 1500) {
  const deadline = Date.now() + budgetMs;
  try {
    if (!job.rapid_id) {
      const d = await rapid(env, `/ajax/download.php?format=mp3&audio_quality=192&add_info=1&max_duration=20&url=${encodeURIComponent(job.src)}`);
      if (!d.id) throw new Error(`rapid start: ${JSON.stringify(d).slice(0, 200)}`);
      const info = d.additional_info || {};
      const guess = splitTitle(info.title || d.info?.title, info.channel?.name);
      const title = job.title || guess.title, performer = job.performer || guess.performer;
      job = { ...job, rapid_id: d.id, title, performer, duration: job.duration || info.duration || null };
      await env.DB.prepare("UPDATE jobs SET rapid_id = ?, title = ?, performer = ?, duration = ? WHERE id = ?")
        .bind(job.rapid_id, title, performer, job.duration, job.id).run();
    }
    while (Date.now() < deadline) {
      const p = await rapid(env, `/api/progress?id=${encodeURIComponent(job.rapid_id)}`);
      if (p.download_url) return await deliver(env, job, p.download_url);
      if (!(await env.DB.prepare("SELECT 1 FROM jobs WHERE id = ? AND state = 'pending'").bind(job.id).first())) return;
      if (p.success === 0 && /error|fail/i.test(p.text || "")) throw new Error(`rapid: ${p.text}`);
      await sleep(pollMs);
    }
    // не успели — крон продолжит
  } catch (e) {
    console.log("job error", job.id, e.message);
    const tries = (job.tries || 0) + 1;
    if (tries >= 3) {
      const fin = await env.DB.prepare("UPDATE jobs SET state = 'failed', tries = ? WHERE id = ? RETURNING chat_id, status_msg")
        .bind(tries, job.id).first();
      if (fin?.chat_id) await edit(env, fin.chat_id, fin.status_msg,
        "🥺 Не получилось скачать этот трек...\nПопробуй другой вариант 💕");
    } else {
      await env.DB.prepare("UPDATE jobs SET tries = ?, rapid_id = NULL, state = 'pending' WHERE id = ?").bind(tries, job.id).run();
    }
  }
}

async function deliver(env, job, fileUrl) {
  // забираем задачу себе, чтобы два обработчика не залили один трек дважды
  const claim = await env.DB.prepare("UPDATE jobs SET state = 'sending' WHERE id = ? AND state = 'pending' RETURNING id")
    .bind(job.id).first();
  if (!claim) return;
  // 1) кладём трек в канал-хранилище — Telegram сам забирает файл по ссылке
  const form = new FormData();
  form.append("chat_id", env.STORAGE_CHAT_ID);
  form.append("title", (job.title || "audio").slice(0, 64));
  if (job.performer) form.append("performer", job.performer.slice(0, 64));
  if (job.duration) form.append("duration", String(job.duration));
  form.append("disable_notification", "true");
  if (job.thumb) {
    try {
      const t = await fetch(job.thumb);
      const buf = t.ok ? await t.arrayBuffer() : null;
      if (buf && buf.byteLength < 200 * 1024) form.append("thumbnail", new Blob([buf], { type: "image/jpeg" }), "cover.jpg");
    } catch {}
  }
  let sent;
  try {
    const f = new FormData();
    for (const [k, v] of form.entries()) f.append(k, v);
    f.append("audio", fileUrl);
    sent = await tgForm(env, "sendAudio", f);
  } catch (e) {
    // Telegram не смог забрать файл сам — передаём его через себя
    console.log("url upload failed, streaming:", e.message);
    const r = await fetch(fileUrl);
    if (!r.ok) throw new Error(`file http ${r.status}`);
    const blob = await r.blob();
    const name = `${job.performer ? job.performer + " - " : ""}${job.title || "audio"}.mp3`;
    form.append("audio", new Blob([blob], { type: "audio/mpeg" }), name);
    sent = await tgForm(env, "sendAudio", form);
  }
  const a = sent.audio || sent.document;
  if (!a) throw new Error("no audio in storage message");

  await saveTrack(env, { key: job.key, file_id: a.file_id, title: job.title || "audio",
    performer: job.performer || "", duration: job.duration });

  // 2) отправляем ей (если она уже нажала на эту песню)
  const fin = await env.DB.prepare("UPDATE jobs SET state = 'done' WHERE id = ? RETURNING chat_id, status_msg")
    .bind(job.id).first();
  if (fin?.chat_id) {
    await tg(env, "sendAudio", { chat_id: fin.chat_id, audio: a.file_id,
      caption: caption(job.title, job.performer), parse_mode: "HTML" });
    await tg(env, "deleteMessage", { chat_id: fin.chat_id, message_id: fin.status_msg }).catch(() => {});
  }
}

async function processPendingJobs(env) {
  const since = Math.floor(Date.now() / 1000) - 15 * 60;
  const { results } = await env.DB.prepare(
    "SELECT * FROM jobs WHERE state = 'pending' AND created >= ? ORDER BY id LIMIT 5"
  ).bind(since).all();
  await env.DB.prepare("UPDATE jobs SET state = 'pending' WHERE state = 'sending' AND created < ?")
    .bind(Math.floor(Date.now() / 1000) - 5 * 60).run();
  await Promise.all(results.map((job) => runJob(env, job, 20000, 2500)));
  await env.DB.prepare("UPDATE jobs SET state = 'expired' WHERE state = 'pending' AND created < ?").bind(since).run();
  await env.DB.prepare("DELETE FROM search_cache WHERE ts < ?").bind(Math.floor(Date.now() / 1000) - 24 * 3600).run();
}

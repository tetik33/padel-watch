'use strict';
// Logic of the WhatsApp -> Telegram bridge that does not need WhatsApp itself (so it can be tested alone).
const crypto = require('crypto');

const MAX_AGE_SEC = 48 * 3600;     // a request disappears 48 hours after it arrived
const MAX_SKEW_SEC = 300;          // a signed request is only valid for 5 minutes
const TZ = 'Europe/Vienna';

function escapeHtml(s) {
    return String(s === undefined || s === null ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ---------- settings.json (all optional; the defaults change nothing) ----------
const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
function normalizeSettings(raw) {
    raw = raw && typeof raw === 'object' ? raw : {};
    const hour = (v, d) => (Number.isInteger(v) && v >= 0 && v <= 23 ? v : d);
    const words = v => (Array.isArray(v) ? v.map(x => String(x).toLowerCase().trim()).filter(Boolean) : []);
    const days = (Array.isArray(raw.weekdays) ? raw.weekdays : []).map(d => DAY_NAMES.findIndex(n => n.toLowerCase() === String(d).slice(0, 3).toLowerCase())).filter(i => i >= 0);
    const sim = typeof raw.dedupe_similarity === 'number' && raw.dedupe_similarity > 0.5 && raw.dedupe_similarity <= 1 ? raw.dedupe_similarity : 0.85;
    return { quietFrom: hour(raw.quiet_from, 23), quietTo: hour(raw.quiet_to, 7), weekdays: new Set(days),
             includeWords: words(raw.include_words), excludeWords: words(raw.exclude_words), similarity: sim };
}

// ---------- time in Vienna ----------
function viennaParts(ms) {
    const f = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, hour12: false, year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric' });
    const o = {};
    for (const p of f.formatToParts(new Date(ms))) o[p.type] = Number(p.value);
    if (o.hour === 24) o.hour = 0;
    return o;
}
function isQuiet(ms, from, to) {
    if (from === to) return false;                 // same hour twice = quiet hours switched off
    const h = viennaParts(ms).hour;
    return from < to ? (h >= from && h < to) : (h >= from || h < to);
}

// ---------- which days does a post talk about? ----------
const DAY_WORDS = [
    [1, /\b(montag|monday|mo\.)/i], [2, /\b(dienstag|tuesday|di\.)/i], [3, /\b(mittwoch|wednesday|mi\.)/i],
    [4, /\b(donnerstag|thursday|do\.)/i], [5, /\b(freitag|friday|fr\.)/i], [6, /\b(samstag|saturday|sa\.|sam\.)/i],
    [0, /\b(sonntag|sunday|so\.|son\.)/i]
];
function mentionedDays(text, nowMs) {
    const days = new Set();
    const t = String(text);
    for (const [d, re] of DAY_WORDS) if (re.test(t)) days.add(d);
    if (/\bwochenende\b|\bweekend\b/i.test(t)) { days.add(6); days.add(0); }
    const now = viennaParts(nowMs);
    const todayIdx = new Date(Date.UTC(now.year, now.month - 1, now.day)).getUTCDay();
    if (/\b(heute|today)\b/i.test(t)) days.add(todayIdx);
    if (/(?<!guten )\b(morgen|tomorrow)\b/i.test(t)) days.add((todayIdx + 1) % 7);
    const re = /\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d)/g;
    let m;
    while ((m = re.exec(t))) {
        const day = Number(m[1]), mon = Number(m[2]);
        if (day < 1 || day > 31 || mon < 1 || mon > 12) continue;
        let year = m[3] ? Number(m[3]) : now.year;
        if (year < 100) year += 2000;
        if (!m[3] && Date.UTC(year, mon - 1, day) < Date.UTC(now.year, now.month - 1, now.day) - 5 * 86400000) year += 1;
        const d = new Date(Date.UTC(year, mon - 1, day));
        if (d.getUTCMonth() === mon - 1) days.add(d.getUTCDay());
    }
    return days;
}

// Is this message a request for players? (the original rules)
function isValidRequest(text) {
    const t = text.toLowerCase();
    const intentWords = ['suche', 'suchen', 'gesucht', 'spieler', 'spielerin', 'brauche', 'ersatz', 'abgesagt', 'frei', 'reservierung', 'reserviert', 'platz', 'spontan', 'finden', 'team'];
    if (!intentWords.some(word => t.includes(word))) return false;
    const isWeekend = /(samstag|sonntag|sam\.|son\.|sa\.|so\.|wochenende|saturday|sunday|weekend)/i.test(t);
    if (isWeekend) return true;
    const timeRegex = /\b(18|19|20)(?:[:.]?(?:00|30))?\s*(?:uhr)?\b/i;
    return timeRegex.test(t);
}

// Original rules + your optional filters from settings.json.
function passesFilters(text, settings, nowMs) {
    if (!isValidRequest(text)) return false;
    const t = text.toLowerCase();
    if (settings.excludeWords.some(w => t.includes(w))) return false;
    if (settings.includeWords.length && !settings.includeWords.some(w => t.includes(w))) return false;
    if (settings.weekdays.size) {
        const days = mentionedDays(text, nowMs);
        if (days.size && ![...days].some(d => settings.weekdays.has(d))) return false;
    }
    return true;
}

// ---------- duplicates: same post in several groups, even if slightly reworded ----------
function cleanText(text) {
    return String(text).toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, '').replace(/\s+/g, ' ').trim();
}
function tokens(clean) { return new Set(clean.split(' ').filter(w => w.length > 1)); }
function similarity(a, b) {
    if (!a.size || !b.size) return 0;
    let inter = 0;
    for (const w of a) if (b.has(w)) inter++;
    return inter / (a.size + b.size - inter);
}
// recent: array of {at, id, clean, tokens}. Drops entries older than 2 h; returns the matching entry or null.
function findDuplicate(recent, clean, nowMs, threshold) {
    for (let i = recent.length - 1; i >= 0; i--) if (nowMs - recent[i].at > 2 * 3600 * 1000) recent.splice(i, 1);
    const tk = tokens(clean);
    return recent.find(r => r.clean === clean || similarity(r.tokens, tk) >= threshold) || null;
}

// ---------- Telegram texts: everything from WhatsApp is escaped ----------
const LINK_RE = /^https:\/\/chat\.whatsapp\.com\/[A-Za-z0-9]+$/;
function groupHtml(name, link) {
    return typeof link === 'string' && LINK_RE.test(link) ? `<a href="${link}">${escapeHtml(name)}</a>` : escapeHtml(name);
}
// Cleans an invite link from group_links.json: spaces, ?query and #parts are removed; anything else returns ''.
function normalizeLink(link) {
    const l = String(link || '').trim().split(/[?#]/)[0];
    return LINK_RE.test(l) ? l : '';
}
function loadGroupLinks(raw) {
    const out = {};
    if (raw && typeof raw === 'object') for (const [jid, link] of Object.entries(raw)) out[String(jid).trim()] = normalizeLink(link);
    return out;
}
// Missing invite links are filled in when the list is read, so posts that arrived before the link was known get it too.
// groupLinks: jid -> link. nameLinks: group name (lower case) -> link.
function splitLinks(all) {
    const byJid = {}, byName = {};
    for (const [k, v] of Object.entries(loadGroupLinks(all))) {
        if (!v) continue;
        if (k.endsWith('@g.us')) byJid[k] = v; else byName[k.toLowerCase()] = v;
    }
    return { byJid, byName };
}
function resolveLink(link, jid, name, links) {
    return normalizeLink(link) || (jid && links.byJid[jid]) || links.byName[String(name || '').trim().toLowerCase()] || '';
}
function enrichEntry(entry, links) {
    return Object.assign({}, entry, {
        link: resolveLink(entry.link, entry.jid, entry.group, links),
        also: (entry.also || []).map(g => Object.assign({}, g, { link: resolveLink(g.link, g.jid, g.name, links) }))
    });
}
function enrichAll(active, links) {
    const out = {};
    for (const [id, e] of Object.entries(active)) out[id] = enrichEntry(e, links);
    return out;
}
// ---------- what a post is about: day, time, place, level (same rules as the WhatsApp summary) ----------
const WEEKDAY_IDX = { montag: 1, monday: 1, dienstag: 2, tuesday: 2, mittwoch: 3, wednesday: 3, donnerstag: 4, thursday: 4,
    freitag: 5, friday: 5, samstag: 6, saturday: 6, sonntag: 0, sunday: 0 };
const MONTH_IDX = { jan: 1, feb: 2, mar: 3, 'mär': 3, apr: 4, may: 5, mai: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, okt: 10,
    nov: 11, dec: 12, dez: 12 };
const VENUES = /padeldome|the dome|padelzone|\bpz\b|europahalle|racketworld|playpadel|sporthotel|alterlaa|stadlau|erdberg|süßenbrunn|süssenbrunn|alte donau/i;
function utcDay(y, m, d) { const t = Date.UTC(y, m - 1, d); const x = new Date(t); return x.getUTCMonth() === m - 1 ? t : null; }
function postDay(text, nowMs) {
    const t = String(text).toLowerCase();
    const n = viennaParts(nowMs === undefined ? Date.now() : nowMs);
    const today = Date.UTC(n.year, n.month - 1, n.day), DAY = 86400000;
    let m = /\b(\d{1,2})\.\s?(\d{1,2})\.(\d{4}|\d{2})?(?!\d)/.exec(t);
    if (m) {
        let y = m[3] ? Number(m[3]) : n.year;
        if (y < 100) y += 2000;
        let d = utcDay(y, Number(m[2]), Number(m[1]));
        if (d !== null && !m[3] && d < today - 5 * DAY) d = utcDay(y + 1, Number(m[2]), Number(m[1]));
        if (d !== null) return d;
    }
    m = /\b(\d{1,2})\.?\s+(jan|feb|mar|mär|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-zä]*/.exec(t);
    if (m) {
        let d = utcDay(n.year, MONTH_IDX[m[2]], Number(m[1]));
        if (d !== null && d < today - 5 * DAY) d = utcDay(n.year + 1, MONTH_IDX[m[2]], Number(m[1]));
        if (d !== null) return d;
    }
    if (/\b(heute|today)\b/.test(t)) return today;
    if (/(?<!guten )\b(morgen|tomorrow)\b/.test(t)) return today + DAY;
    const todayIdx = new Date(today).getUTCDay();
    for (const [name, idx] of Object.entries(WEEKDAY_IDX)) {
        if (new RegExp(`\\b${name}\\b`).test(t)) return today + ((idx - todayIdx + 7) % 7) * DAY;
    }
    return null;
}
function hmLabel(h, m) { return m && m !== '00' ? `${Number(h)}:${m}` : `${Number(h)}`; }
function postTime(text) {
    const t = String(text).toLowerCase();
    const re = /(?<![\d.,:])(\d{1,2})(?:[:.]([0-5]\d))?\s*(?:uhr)?\s*(?:-|–|—|bis|to)\s*(\d{1,2})(?:[:.]([0-5]\d))?(?![\d,])/g;
    let m;
    while ((m = re.exec(t))) {
        const h1 = Number(m[1]), h2 = Number(m[3]);
        if (h1 >= 6 && h1 <= 23 && h2 >= 0 && h2 <= 24 && h1 !== h2) return `${hmLabel(m[1], m[2])}–${hmLabel(m[3], m[4])}`;
    }
    m = /(?<![\d.,])(\d{1,2}):([0-5]\d)(?![\d.])|(?<![\d.,])(\d{1,2})\s*uhr/.exec(t);
    if (m) {
        const h = m[1] || m[3];
        if (Number(h) >= 6 && Number(h) <= 23) return hmLabel(h, m[2]);
    }
    return null;
}
function cleanLine(s) { return String(s).replace(/^[^\p{L}\p{N}€]+/u, '').trim(); }
function postPlace(text) {
    const lines = String(text).split('\n');
    for (const l of lines) if (/^\s*(📍|📌)/u.test(l)) return cleanLine(l).split(',')[0].slice(0, 60) || null;
    for (const l of lines) {
        if (VENUES.test(l) && l.length < 80) return cleanLine(cleanLine(l).replace(/^(ort|location|wo)\s*:\s*/i, '')).split(',')[0].slice(0, 60);
    }
    return null;
}
function postLevel(text) {
    for (const l of String(text).split('\n')) {
        if (/^\s*(📈|🎯)/u.test(l) || /^\s*level\s*:/i.test(l)) return cleanLine(l).replace(/^level\s*:\s*/i, '').slice(0, 50) || null;
    }
    const m = /\b((?:low|mid|high)[\s–/-]*(?:mid|high)?[\s–/-]*(?:advanced|adv|intermediate|exp\w*)|anfänger\w*|beginner|starter|c[12])\b/i.exec(String(text));
    return m ? m[1] : null;
}
function parsePost(text, nowMs) {
    return { day: postDay(text, nowMs), time: postTime(text), place: postPlace(text), level: postLevel(text) };
}
const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
function dayLabel(dayMs, nowMs) {
    if (dayMs === null || dayMs === undefined) return null;
    const n = viennaParts(nowMs === undefined ? Date.now() : nowMs);
    const today = Date.UTC(n.year, n.month - 1, n.day);
    if (dayMs === today) return 'Today';
    if (dayMs === today + 86400000) return 'Tomorrow';
    const d = new Date(dayMs);
    return `${WD[d.getUTCDay()]} ${String(d.getUTCDate()).padStart(2, '0')}.${String(d.getUTCMonth() + 1).padStart(2, '0')}`;
}
// Requests whose game day is over (the Telegram message can go).
function pastIds(active, nowMs) {
    const n = viennaParts(nowMs === undefined ? Date.now() : nowMs);
    const today = Date.UTC(n.year, n.month - 1, n.day);
    return Object.entries(active).filter(([, e]) => {
        const sent = (e.timestamp || 0) * 1000 || nowMs;
        const day = postDay(e.text || '', sent);
        return day !== null && day < today;
    }).map(([id]) => id);
}

// The alert: what and when first (like the other Live alerts), the whole post folded.
function buildTelegramMessage({ senderName, groupName, inviteLink, text, also, nowMs }) {
    const p = parsePost(text, nowMs);
    const head = [dayLabel(p.day, nowMs), p.time, p.place].filter(Boolean).map(escapeHtml).join(' · ');
    const first = escapeHtml(String(text).split('\n').map(s => s.trim()).find(Boolean) || '').slice(0, 80);
    let groups = groupHtml(groupName, inviteLink);
    if (also && also.length) groups += ` · also in ${also.map(g => groupHtml(g.name, g.link)).join(', ')}`;
    return ['<b>WHATSAPP · PLAYER WANTED</b>', `<b>${head || first}</b>`, p.level ? `Level ${escapeHtml(p.level)}` : '',
            `<blockquote expandable>${escapeHtml(text)}</blockquote>`, `👤 ${escapeHtml(senderName)} · ${groups}`]
        .filter(Boolean).join('\n');
}
// One message for everything that arrived during the quiet hours (Telegram allows 4096 characters).
function buildDigest(entries) {
    const head = `🌙 <b>Padel requests since last evening (${entries.length})</b>`;
    const parts = [];
    let used = head.length;
    let shown = 0;
    for (const e of entries) {
        const groups = groupHtml(e.group, e.link) + (e.also && e.also.length ? ` (+ ${e.also.map(g => groupHtml(g.name, g.link)).join(', ')})` : '');
        const block = `<b>${shown + 1}. ${escapeHtml(e.sender)}</b> · ${groups}\n<i>${escapeHtml(e.text)}</i>`;
        if (used + block.length + 2 > 3700) break;
        parts.push(block); used += block.length + 2; shown++;
    }
    const more = entries.length > shown ? `\n\n…and ${entries.length - shown} more (button "WhatsApp Summary")` : '';
    return `${head}\n\n${parts.join('\n\n')}${more}`;
}

// ---------- reading a WhatsApp message: text, photo/video captions, disappearing and view-once messages ----------
const WRAPPERS = ['ephemeralMessage', 'viewOnceMessage', 'viewOnceMessageV2', 'viewOnceMessageV2Extension',
    'documentWithCaptionMessage', 'editedMessage'];
function unwrap(message) {
    let m = message;
    for (let i = 0; i < 5 && m && typeof m === 'object'; i++) {
        const w = WRAPPERS.find(k => m[k] && m[k].message);
        if (!w) break;
        m = m[w].message;
    }
    return m || {};
}
function messageText(message) {
    const m = unwrap(message);
    return String(m.conversation || (m.extendedTextMessage && m.extendedTextMessage.text) ||
        (m.imageMessage && m.imageMessage.caption) || (m.videoMessage && m.videoMessage.caption) ||
        (m.documentMessage && m.documentMessage.caption) || '');
}
// An edited post ({id, text}) or a deleted post ({id, deleted: true}); null for a normal message.
const MESSAGE_EDIT = 14, REVOKE = 0;
function changeOf(message) {
    const p = unwrap(message).protocolMessage;
    if (!p || !p.key || !p.key.id) return null;
    if (p.type === MESSAGE_EDIT && p.editedMessage) return { id: p.key.id, text: messageText(p.editedMessage) };
    if (p.type === REVOKE) return { id: p.key.id, deleted: true };
    return null;
}

// ---------- HTTPS: a self-made certificate (no extra package needed). The listener checks its fingerprint. ----------
function derLen(n) {
    if (n < 128) return Buffer.from([n]);
    const b = [];
    while (n > 0) { b.unshift(n & 0xff); n >>= 8; }
    return Buffer.from([0x80 | b.length, ...b]);
}
function der(tag, ...parts) { const body = Buffer.concat(parts); return Buffer.concat([Buffer.from([tag]), derLen(body.length), body]); }
function utcTime(d) {
    const p = n => String(n).padStart(2, '0');
    return `${p(d.getUTCFullYear() % 100)}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}${p(d.getUTCHours())}${p(d.getUTCMinutes())}${p(d.getUTCSeconds())}Z`;
}
function makeSelfSignedCert(nowMs) {
    const { privateKey, publicKey } = crypto.generateKeyPairSync('ec', { namedCurve: 'prime256v1' });
    const now = nowMs === undefined ? Date.now() : nowMs;
    const algId = der(0x30, Buffer.from('06082a8648ce3d040302', 'hex'));               // ecdsa-with-SHA256
    const name = der(0x30, der(0x31, der(0x30, Buffer.from('0603550403', 'hex'), der(0x0c, Buffer.from('padel-watch')))));
    const serial = crypto.randomBytes(16); serial[0] = (serial[0] & 0x7f) || 1;
    const validity = der(0x30, der(0x17, Buffer.from(utcTime(new Date(now - 86400000)))),
        der(0x17, Buffer.from(utcTime(new Date(now + 3650 * 86400000)))));
    const tbs = der(0x30, Buffer.from('a003020102', 'hex'), der(0x02, serial), algId, name, validity, name,
        publicKey.export({ type: 'spki', format: 'der' }));
    const sig = crypto.sign('sha256', tbs, privateKey);
    const certDer = der(0x30, tbs, algId, der(0x03, Buffer.concat([Buffer.from([0]), sig])));
    const b64 = certDer.toString('base64').match(/.{1,64}/g).join('\n');
    return { key: privateKey.export({ type: 'pkcs8', format: 'pem' }), cert: `-----BEGIN CERTIFICATE-----\n${b64}\n-----END CERTIFICATE-----\n` };
}
// SHA-256 of the certificate, like AB:CD:… (this goes into the GitHub secret WISPBYTE_FINGERPRINT)
function fingerprint(certPem) {
    const b64 = String(certPem).replace(/-----[^-]+-----/g, '').replace(/\s+/g, '');
    return crypto.createHash('sha256').update(Buffer.from(b64, 'base64')).digest('hex').toUpperCase().match(/.{2}/g).join(':');
}

// ---------- request signature (key never travels) ----------
function signature(key, ts, path) {
    return crypto.createHmac('sha256', key).update(`${ts}\n${path}`).digest('hex');
}
function verifyRequest(key, headers, path, nowMs) {
    if (!key) return false;
    const ts = String(headers['x-ts'] || '');
    const sig = String(headers['x-sig'] || '');
    if (!/^\d{9,12}$/.test(ts) || !/^[0-9a-f]{64}$/.test(sig)) return false;
    const now = (nowMs === undefined ? Date.now() : nowMs) / 1000;
    if (Math.abs(now - Number(ts)) > MAX_SKEW_SEC) return false;
    const expected = Buffer.from(signature(key, ts, path), 'hex');
    return crypto.timingSafeEqual(expected, Buffer.from(sig, 'hex'));
}

// ---------- housekeeping ----------
// Removes requests older than 48 hours. Entries without a timestamp get one now.
function purgeExpired(active, nowSec) {
    const removed = [];
    for (const [id, entry] of Object.entries(active)) {
        if (!entry.timestamp) { entry.timestamp = nowSec; entry.timestampGuess = true; continue; }   // arrival time unknown
        if (nowSec - entry.timestamp > MAX_AGE_SEC) { removed.push([id, entry]); delete active[id]; }
    }
    return removed;
}
// A digest message is shared by several requests: delete it only when none of them is left.
function stillShared(active, tgMessageId) {
    return !!tgMessageId && Object.values(active).some(e => e.tgMessageId === tgMessageId);
}
function backupsToDelete(names, keep) {
    return names.filter(n => /^auth_info_\d{8}$/.test(n)).sort().slice(0, Math.max(0, names.filter(n => /^auth_info_\d{8}$/.test(n)).length - keep));
}

// The web address the listener reads. Every path needs a valid signature; there is no open endpoint.
function createHandler(getKey, getActive, nowFn, getInfo) {
    return (req, res) => {
        const path = String(req.url || '').split('?')[0];
        const now = nowFn ? nowFn() : Date.now();
        if (req.method !== 'GET' || !verifyRequest(getKey(), req.headers, path, now)) {
            res.writeHead(401, { 'Content-Type': 'text/plain' });
            return res.end('unauthorized');
        }
        const active = getActive();
        if (path === '/summary') {
            res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
            return res.end(JSON.stringify(active));
        }
        if (path === '/status') {
            const info = getInfo ? getInfo() : {};
            res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
            return res.end(JSON.stringify({ status: 'online', activeGames: Object.keys(active).length, whatsapp: info.whatsapp || 'unknown', queued: info.queued || 0 }));
        }
        res.writeHead(404, { 'Content-Type': 'text/plain' });
        res.end('Not found');
    };
}

module.exports = { parsePost, dayLabel, pastIds, unwrap, messageText, changeOf, makeSelfSignedCert, fingerprint, MAX_AGE_SEC, MAX_SKEW_SEC, escapeHtml, normalizeSettings, normalizeLink, loadGroupLinks, splitLinks, resolveLink, enrichEntry, enrichAll, viennaParts, isQuiet, mentionedDays, isValidRequest, passesFilters,
    cleanText, tokens, similarity, findDuplicate, buildTelegramMessage, buildDigest, signature, verifyRequest, purgeExpired, stillShared, backupsToDelete, createHandler };

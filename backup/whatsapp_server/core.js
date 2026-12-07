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
             includeWords: words(raw.include_words), excludeWords: words(raw.exclude_words), similarity: sim,
             weekdayFrom: hour(raw.weekday_from, 17) };
}

// ---------- time in Vienna ----------
function viennaParts(ms) {
    const f = new Intl.DateTimeFormat('en-GB', { timeZone: TZ, hour12: false, year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric' });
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

// ---------- is this a game that needs players? (rules of 2026-11-29, from the groups' real posts) ----------
const INTENT = /\b(such\w*|gesucht|brauch\w*|fehl\w*|ersatz|ausfall|abgesagt|spontan|mitspieler\w*|spieler\w*|personen?|hat wer|wer hat (lust|zeit)|noch \d|looking for|need(s|ed)?|anyone|who wants|join us|players?)\b|platz (ist )?frei|frei(er|e)? platz|\bspots? (left|free)\b/i;
const NOT_A_GAME = [
    ['tournament', /turnier|tournament|\bturbo|mixed[- ]?(mittwoch|turnier)|padel-austria\.at\/ranked/i],
    ['player looking for a game', /\b(sucht|braucht)\s+(jemand|wer)\b|\bsuchen?\s+(noch\s+)?(wo|ein(e|en)?\s+(spiel|match|runde))\b|\blooking for (a )?(game|match|group)\b|\bwho needs? (a )?player\b/i],
];
const FEMALE = /\bdamen?\b|\bspielerin(nen)?\b|\bmitspielerin(nen)?\b|\bstarterin\b|\bfrau(en)?\b/i;
const ANY_PLAYER = /spieler\s*[:/*(]\s*in|spieler(?!in)\w*|mitspieler(?!in)\w*|\bpersonen?\b|\bplayers?\b|\bleute\b|\bteam\b|\bjemand\b/i;

// The bot's Urgent search (state/urgent_settings.txt on GitHub): "on <since> days=3 wd=1111111 from=7 to=21".
// While it is on, games on its days and at its times are sent even when the normal rules would skip them.
function urgentWindow(text, nowMs) {
    const words = String(text || '').trim().split(/\s+/);
    if (words[0] !== 'on') return null;
    const since = Date.parse(words[1] || '');
    if (!Number.isFinite(since) || nowMs - since > 48 * 3600 * 1000) return null;     // ends after 48 hours
    const w = { days: 3, mask: '1111111', from: 0, to: 24 * 60 };
    for (const word of words.slice(2)) {
        const [k, v] = word.split('=');
        if (k === 'days' && /^\d+$/.test(v)) w.days = Math.min(Number(v), 15);
        else if (k === 'wd' && /^[01]{7}$/.test(v)) w.mask = v;
        else if ((k === 'from' || k === 'to') && /^\d{1,2}(:\d{2})?$/.test(v)) {
            const [h, m] = v.split(':').map(Number);
            w[k] = h * 60 + (m || (k === 'to' && h >= 21 ? 30 : 0));
        }
    }
    return w;
}
function inUrgent(w, p, nowMs) {
    if (!w) return false;
    const today = todayUtc(nowMs);
    const day = p.day !== null ? p.day : today;
    if (day < today || day >= today + w.days * 86400000) return false;
    const wd = (new Date(day).getUTCDay() + 6) % 7;                       // the mask starts with Monday
    if (w.mask[wd] !== '1') return false;
    return !p.starts.length || p.starts.some(m => m >= w.from && m <= w.to);
}

// The reason a post is NOT sent, or null when it is a game that needs players.
function skipReason(text, settings, nowMs) {
    const t = String(text);
    if (!INTENT.test(t)) return 'no player request';
    for (const [why, re] of NOT_A_GAME) if (re.test(t)) return why;
    if (FEMALE.test(t) && !ANY_PLAYER.test(t.replace(FEMALE, ''))) return 'women only';
    const p = parsePost(t, nowMs);
    if (p.day === null && !p.time && !/\b(spontan|jetzt|heute|today|tonight)\b/i.test(t)) return 'no day or time';
    const lower = t.toLowerCase();
    if (settings.excludeWords && settings.excludeWords.some(w => lower.includes(w))) return 'excluded word';
    if (settings.includeWords && settings.includeWords.length && !settings.includeWords.some(w => lower.includes(w))) return 'missing include word';
    if (inUrgent(settings.urgent, p, nowMs)) return null;                 // your Urgent search wants exactly this
    const day = p.day !== null ? p.day : todayUtc(nowMs);
    const wd = new Date(day).getUTCDay();
    if (settings.weekdays && settings.weekdays.size && p.day !== null && !settings.weekdays.has(wd)) return 'weekday not wanted';
    // Monday to Friday: only games that start in the evening (weekend: any time). Unknown start: sent.
    const from = settings.weekdayFrom === undefined ? 17 : settings.weekdayFrom;
    if (wd >= 1 && wd <= 5 && p.starts.length && !p.starts.some(m => m >= from * 60)) return `weekday before ${from}:00`;
    return null;
}
function isValidRequest(text, nowMs) { return skipReason(text, { weekdayFrom: 0 }, nowMs === undefined ? Date.now() : nowMs) === null; }
function passesFilters(text, settings, nowMs) { return skipReason(text, settings, nowMs) === null; }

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
// The weekday written just before a date: "Mo. 30.12.", "Mittwoch, 2.12.", "So. 29.11"
const WD_SHORT = { mo: 1, di: 2, mi: 3, do: 4, fr: 5, sa: 6, so: 0, mon: 1, tue: 2, wed: 3, thu: 4, fri: 5, sat: 6, sun: 0 };
function weekdayBefore(t, at) {
    const before = t.slice(Math.max(0, at - 16), at);
    const m = /([a-zä]+)\.?,?\s*(den\s*)?$/.exec(before);
    if (!m) return null;
    const w = m[1];
    if (WEEKDAY_IDX[w] !== undefined) return WEEKDAY_IDX[w];
    return WD_SHORT[w] !== undefined ? WD_SHORT[w] : null;
}
function utcDay(y, m, d) { const t = Date.UTC(y, m - 1, d); const x = new Date(t); return x.getUTCMonth() === m - 1 ? t : null; }
function postDay(text, nowMs) {
    const t = String(text).toLowerCase();
    const n = viennaParts(nowMs === undefined ? Date.now() : nowMs);
    const today = Date.UTC(n.year, n.month - 1, n.day), DAY = 86400000;
    let m = /\b(\d{1,2})\.\s?(\d{1,2})(?:\.(\d{4}|\d{2})?)?(?![\d:]|\.\d)/.exec(t);
    if (m) {
        let y = m[3] ? Number(m[3]) : n.year;
        if (y < 100) y += 2000;
        let d = utcDay(y, Number(m[2]), Number(m[1]));
        if (d !== null && !m[3] && d < today - 5 * DAY) d = utcDay(y + 1, Number(m[2]), Number(m[1]));
        // "Mo. 30.12." when 30.12 is a Wednesday: the weekday wins if the month next to it fits ("30.11.")
        const named = weekdayBefore(t, m.index);
        if (d !== null && named !== null && new Date(d).getUTCDay() !== named) {
            for (const k of [-1, 1]) {
                const alt = utcDay(y + (Number(m[2]) + k === 0 ? -1 : Number(m[2]) + k === 13 ? 1 : 0), ((Number(m[2]) + k + 11) % 12) + 1, Number(m[1]));
                if (alt !== null && new Date(alt).getUTCDay() === named && alt >= today - DAY) return alt;
            }
        }
        if (d !== null) return d;
    }
    m = /\b(\d{1,2})\.?\s+(jan|feb|mar|mär|apr|may|mai|jun|jul|aug|sep|oct|okt|nov|dec|dez)[a-zä]*/.exec(t);
    if (m) {
        let d = utcDay(n.year, MONTH_IDX[m[2]], Number(m[1]));
        if (d !== null && d < today - 5 * DAY) d = utcDay(n.year + 1, MONTH_IDX[m[2]], Number(m[1]));
        if (d !== null) return d;
    }
    if (/(?<!guten )\b(morgen|tomorrow)\b/.test(t)) return today + DAY;
    if (/\b(heute|today|tonight)\b/.test(t)) return today;
    const todayIdx = new Date(today).getUTCDay();
    for (const [name, idx] of Object.entries(WEEKDAY_IDX)) {
        if (new RegExp(`\\b${name}\\b`).test(t)) return today + ((idx - todayIdx + 7) % 7) * DAY;
    }
    if (/\b(jetzt|spontan)\b/.test(t)) return today;        // "spontan jetzt Zeit": today
    return null;
}
function hmLabel(h, m) { return m && m !== '00' && m !== '0' ? `${Number(h)}:${m.padEnd(2, '0')}` : `${Number(h)}`; }
// Times: "18-20", "16:30-18:30h", "14.00-16.00", "10:00 bis 12:00", "18h", "7pm", "um 18 Uhr", "20-22 oder 21-23".
function postTimes(text) {
    const t = String(text).toLowerCase().replace(/\d{1,2}\.\d{1,2}\.(\d{2,4})?/g, ' ');   // dates are not times
    const ampm = (h, ap) => (ap === 'pm' && h < 12 ? h + 12 : ap === 'am' && h === 12 ? 0 : h);
    const out = [];
    const range = /(?<![\d.,:])(\d{1,2})(?:[:.]([0-5]\d?))?\s*(am|pm|uhr|h)?\s*(?:-|–|—|bis|to|until)\s*(\d{1,2})(?:[:.]([0-5]\d?))?\s*(am|pm)?(?![\d,])/g;
    let m;
    while ((m = range.exec(t))) {
        const h1 = ampm(Number(m[1]), m[3] || m[6]), h2 = ampm(Number(m[4]), m[6]);
        if (h1 >= 6 && h1 <= 23 && h2 >= 0 && h2 <= 24 && h1 !== h2)
            out.push({ label: `${hmLabel(h1, m[2])}–${hmLabel(h2, m[5])}`, start: h1 * 60 + Number((m[2] || '0').padEnd(2, '0')) });
    }
    if (!out.length) {
        const one = /(?<![\d.,])(\d{1,2})[:.]([0-5]\d)(?![\d.])|(?<![\d.,])(\d{1,2})\s*(uhr|h\b|pm|am)/g;
        while ((m = one.exec(t))) {
            const h = m[1] ? Number(m[1]) : ampm(Number(m[3]), m[4]);
            if (h < 6 || h > 23) continue;
            const until = /(bis|until)\s*$/.test(t.slice(Math.max(0, m.index - 8), m.index));
            out.push({ label: (until ? 'until ' : '') + hmLabel(h, m[2]), start: until ? null : h * 60 + Number(m[2] || 0) });
            break;
        }
    }
    return out;
}
function postTime(text) { const ts = postTimes(text); return ts.length ? ts.map(x => x.label).join(' / ') : null; }

// Known clubs, also as the groups write them (PD = Padeldome, PZ = Padelzone, SB = Süßenbrunn).
const CLUBS = [
    [/erdberg/i, 'Padeldome Erdberg'], [/stadlau|stadtlau|the dome(?!\s*\/\s*s)/i, 'Padeldome Stadlau'],
    [/s(ü|ue|u)(ß|ss)enbrunn|\bsb\b/i, 'Padeldome Süßenbrunn'], [/alte donau/i, 'Padeldome Alte Donau'],
    [/alt\s*erlaa|alterlaa/i, 'Padeldome Alterlaa'], [/europahalle/i, 'Padeldome Europahalle'],
    [/sporthotel/i, 'Padelzone Sporthotel'], [/floridsdorf/i, 'Padelzone Floridsdorf'], [/hagenbrunn/i, 'Padelzone Hagenbrunn'],
    [/wienerberg/i, 'Padelzone Wienerberg'], [/stockerau/i, 'Padelzone Stockerau'], [/racket\s*world/i, 'Racketworld'],
    [/performance center/i, 'Padel Performance Center'], [/g(ä|ae)nserndorf/i, 'Gänserndorf'],
];
const PLACE_MARK = /^\s*(?:•\s*)?(📍|📌|🏠|🏟|🏟️|🏡)/u;
const EMOJI = /[\p{Extended_Pictographic}\u{1F1E6}-\u{1F1FF}]/u;
function cleanLine(s) { return String(s).replace(/^[^\p{L}\p{N}€]+/u, '').trim(); }
function upTo(s, n) { return s.length > n ? s.slice(0, n - 1) + '…' : s; }
function postPlace(text) {
    const lines = String(text).split('\n');
    for (const l of lines) {
        const at = l.search(PLACE_MARK);
        if (at < 0) continue;
        let rest = l.replace(PLACE_MARK, '');
        const stop = rest.search(EMOJI);                         // one-line posts: the place ends at the next emoji
        if (stop > 0) rest = rest.slice(0, stop);
        rest = cleanLine(rest).replace(/^(ort|location|wo)\s*:\s*/i, '').split(',')[0].trim();
        if (rest) return upTo(rest, 50);
    }
    // inline place marker in a one-line post: "📍 Padel ERDBERG Platz 6📅 Sonntag…"
    const inline = /📍\s*([^\n📅⏰🕒🕑🕗🕘🕙🕚🕛🗓]{3,60})/u.exec(String(text));
    if (inline) return upTo(cleanLine(inline[1]).split(',')[0].trim(), 50);
    for (const [re, name] of CLUBS) if (re.test(text)) return name;
    return null;
}
// Level: the line with 📈 🎯 🏆 💪 📊, "Level:", "Niveau:", or the bullet lines under "Level:".
const LEVEL_MARK = /^\s*(?:•\s*)?(📈|🎯|🏆|💪|📊)/u;
const LEVEL_WORD = /\b(starter(in)?|anfänger\w*|beginner|low|mid|high|intermediate|advanced?|adv\b|expert|exp\b|c[12]\b)/i;
function postLevel(text) {
    const lines = String(text).split('\n');
    const tidy = s => upTo(cleanLine(s).replace(/^(level|niveau)\s*:?\s*/i, '').replace(/\s+spieler\b/gi, '').replace(/\s+/g, ' ').trim(), 50);
    for (let i = 0; i < lines.length; i++) {
        const l = lines[i];
        if (/^\s*(level|niveau)\s*:?\s*$/i.test(cleanLine(l))) {         // "Level:" and the next lines
            const more = [];
            for (let j = i + 1; j < lines.length && cleanLine(lines[j]) && LEVEL_WORD.test(lines[j]); j++) more.push(tidy(lines[j]));
            if (more.length) return upTo(more.join(' / '), 60);
        }
        if (LEVEL_MARK.test(l) || /^\s*(level|niveau)\b/i.test(cleanLine(l))) {
            let rest = l.replace(LEVEL_MARK, '');
            const stop = rest.search(EMOJI);
            if (stop > 0) rest = rest.slice(0, stop);
            if (LEVEL_WORD.test(rest) || /^\s*(level|niveau)\s*:\s*\S/i.test(cleanLine(l))) return tidy(rest);
        }
    }
    const inline = /(?:🏆|📈|🎯)\s*([^\n📍📅⏰💰💵👥]{3,50})/u.exec(String(text));
    if (inline && LEVEL_WORD.test(inline[1])) return tidy(inline[1]);
    for (const l of lines) {
        const m = /((?:starter(?:in)?|anfänger|beginner|low|mid|high)[^\n?!]{0,40}?(?:\+\+|\+|advanced?|adv\.?|intermediate|expert|exp\b)(?:\s*\(c[12]\))?(?:\s*(?:\/|-|–|bis)\s*[^\n?!]{0,25}?(?:\+\+|\+|advanced?|adv\.?|intermediate|expert|exp\b))?)/i.exec(l);
        if (m) return tidy(m[1]);
    }
    return null;
}
// How many players are needed: "Suche 3 Spieler", "Suche noch 3", "2x Mid. Adv.", "Looking for 2", "ein Team" = 2.
const NUM = { ein: 1, eine: 1, einen: 1, einer: 1, one: 1, a: 1, zwei: 2, two: 2, drei: 3, three: 3, team: 2 };
function neededCount(text) {
    const t = String(text).toLowerCase();
    if (/\b(such\w*|brauch\w*)\s+(noch\s+)?ein(en)? team\b/.test(t)) return 2;
    let m = /\b(?:such\w*|gesucht|brauch\w*|looking for|need|find|fehl\w*)\s+(?:noch\s+)?(?:ganz dringend noch\s+|spontan\s+|sehr spontane?\s+)?(\d|ein(?:e[nr]?)?|zwei|drei|one|two|three|a)\b(?:\s*(?:x\s*)?(?:sehr\s+)?(?:spontane?\s+)?(?:padel\s+)?(?:spieler|personen?|person|mitspieler|players?|leute|dame))?/.exec(t);
    if (m) return NUM[m[1]] || Number(m[1]) || null;
    m = /\bnoch\s+(\d)\b|\b(\d)\s+noch\b/.exec(t);
    if (m) return Number(m[1] || m[2]);
    m = /\bein team\b/.exec(t);
    if (m) return 2;
    m = /(?:📈|level)[^\n]*?\b(\d)\s*x\b/u.exec(t);
    return m ? Number(m[1]) : null;
}
// A short follow-up of the poster: full ("Voll"), or how many are still needed ("Noch 2", "1 noch", "*2 Spieler").
function followUp(text) {
    const t = String(text).trim().toLowerCase();
    if (t.length > 60) return null;
    if (/^\W*(voll|full|ausgebucht|vergeben|erledigt|done|gefunden|found|geschlossen|closed)\b/.test(t) || /^\W*(sind|ist|wir sind)\s+(jetzt\s+)?voll\b/.test(t)) return { full: true };
    const m = /^\W*(?:\*\s*)?(?:noch\s+(\d)|(\d)\s+noch|(?:such\w*|wir such\w*)\s+noch\s+(\d|ein\w*)|(\d)\s+(?:spieler|personen?|mitspieler))/.exec(t);
    if (m) { const v = m[1] || m[2] || m[3] || m[4]; return { needed: NUM[v] || Number(v) }; }
    return null;
}
function parsePost(text, nowMs) {
    const times = postTimes(text);
    return { day: postDay(text, nowMs), time: times.length ? times.map(x => x.label).join(' / ') : null,
             starts: times.map(x => x.start).filter(x => x !== null), place: postPlace(text), level: postLevel(text),
             needed: neededCount(text) };
}
function todayUtc(nowMs) { const n = viennaParts(nowMs); return Date.UTC(n.year, n.month - 1, n.day); }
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
// Telegram messages older than 45 hours (MAX_SHOWN_SEC): deleted while Telegram still allows it (48 hours).
// The time the message was sent counts (tgSentAt), else the time of the WhatsApp post (always earlier).
const MAX_SHOWN_SEC = 45 * 3600;
// state/vacation.txt of the bot ("until=<iso> since=<iso>"): true while the vacation runs.
function vacationActive(text, nowMs) {
    const keep = /keep=(\S*)/.exec(String(text || ''));
    if (keep && keep[1].split(',').includes('whatsapp')) return false;     // WhatsApp kept on
    const m = /until=(\S+)/.exec(String(text || ''));
    const until = m ? Date.parse(m[1]) : NaN;
    return Number.isFinite(until) && until > (nowMs === undefined ? Date.now() : nowMs);
}
function shownTooLongIds(active, nowMs) {
    nowMs = nowMs === undefined ? Date.now() : nowMs;
    return Object.entries(active).filter(([, e]) => {
        if (!e.tgMessageId) return false;
        const sent = e.tgSentAt ? Date.parse(e.tgSentAt) : (e.timestamp || 0) * 1000;
        return Number.isFinite(sent) && sent > 0 && nowMs - sent > MAX_SHOWN_SEC * 1000;
    }).map(([id]) => id);
}
// Requests that are over (the Telegram message can go): the game day has passed, the game started more than
// 1 hour ago, or the post names neither a day nor a time and is older than 24 hours.
function pastIds(active, nowMs) {
    nowMs = nowMs === undefined ? Date.now() : nowMs;
    const n = viennaParts(nowMs);
    const today = Date.UTC(n.year, n.month - 1, n.day);
    const nowMin = n.hour * 60 + (n.minute || 0);
    return Object.entries(active).filter(([, e]) => {
        const sent = (e.timestamp || 0) * 1000 || nowMs;
        const day = postDay(e.text || '', sent);
        const starts = postTimes(e.text || '').map(x => x.start).filter(x => x !== null);
        const gameDay = day !== null ? day : (starts.length ? todayUtc(sent) : null);
        if (gameDay !== null && gameDay < today) return true;
        if (gameDay === today && starts.length && nowMin >= Math.max(...starts) + 60) return true;
        return gameDay === null && nowMs - sent > 24 * 3600 * 1000;
    }).map(([id]) => id);
}

// The alert: what and when first (like the other Live alerts), the whole post folded.
function buildTelegramMessage({ senderName, groupName, inviteLink, text, also, nowMs, needed }) {
    const p = parsePost(text, nowMs);
    const want = needed !== undefined && needed !== null ? needed : p.needed;
    const still = needed !== undefined && needed !== null && p.needed && needed < p.needed;
    const count = want ? (still ? `${want} still needed` : `${want} needed`) : '';
    const head = [dayLabel(p.day, nowMs), p.time, p.place].filter(Boolean).map(escapeHtml).concat(count ? [`<u>${count}</u>`] : []).join(' · ');
    const first = escapeHtml(String(text).split('\n').map(s => s.trim()).find(Boolean) || '').slice(0, 80);
    let groups = groupHtml(groupName, inviteLink);
    if (also && also.length) groups += ` · also in ${also.map(g => groupHtml(g.name, g.link)).join(', ')}`;
    return ['🟫 <b>WHATSAPP · PLAYER WANTED</b>', `<b>${head || first}</b>`, p.level ? `Level ${escapeHtml(p.level)}` : '',
            `<blockquote expandable>${escapeHtml(text)}</blockquote>`, `👤 ${escapeHtml(senderName)} · ${groups}`]
        .filter(Boolean).join('\n');
}
// The same game posted again by the same person (also hours later): same day and same first time.
function sameGame(a, b, nowMs) {
    const pa = parsePost(a, nowMs), pb = parsePost(b, nowMs);
    if (pa.day === null || pa.day !== pb.day) return false;
    if (pa.starts.length && pb.starts.length) return pa.starts[0] === pb.starts[0];
    return similarity(tokens(cleanText(a)), tokens(cleanText(b))) >= 0.6;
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
function createHandler(getKey, getActive, nowFn, getInfo, onIphone) {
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
            return res.end(JSON.stringify({ status: 'online', activeGames: Object.keys(active).length, whatsapp: info.whatsapp || 'unknown',
                                            queued: info.queued || 0, iphone: info.iphone || null,
                                            telegram: info.telegram || null, pending: info.pending || 0,
                                            files: info.files || null }));
        }
        if (path === '/iphone') {          // the Padelzone check on the iPhone says it ran (shown in the bot's status)
            const kind = (/[?&]kind=([a-z]{1,12})/.exec(String(req.url)) || [])[1] || 'check';
            const v = (/[?&]v=([0-9a-f]{8})/.exec(String(req.url)) || [])[1] || null;   // which file the iPhone runs
            if (onIphone) onIphone(kind, now, v);
            res.writeHead(200, { 'Content-Type': 'text/plain' });
            return res.end('ok');
        }
        res.writeHead(404, { 'Content-Type': 'text/plain' });
        res.end('Not found');
    };
}

module.exports = { parsePost, dayLabel, pastIds, shownTooLongIds, MAX_SHOWN_SEC, vacationActive, unwrap, messageText, changeOf, makeSelfSignedCert, fingerprint, MAX_AGE_SEC, MAX_SKEW_SEC, escapeHtml, normalizeSettings, normalizeLink, loadGroupLinks, splitLinks, resolveLink, enrichEntry, enrichAll, viennaParts, isQuiet, mentionedDays, isValidRequest, passesFilters, skipReason, urgentWindow, inUrgent, postTimes, postTime, postPlace, postLevel, neededCount, followUp, sameGame,
    cleanText, tokens, similarity, findDuplicate, buildTelegramMessage, buildDigest, signature, verifyRequest, purgeExpired, stillShared, backupsToDelete, createHandler };

'use strict';
const { default: makeWASocket, useMultiFileAuthState, fetchLatestWaWebVersion, DisconnectReason, Browsers } = require('@whiskeysockets/baileys');
const qrcode = require('qrcode-terminal');
const axios = require('axios');
const fs = require('fs');
const http = require('http');
const https = require('https');
const path = require('path');
const P = require('pino');
const core = require('./core');

// ---- Secrets: NOT in this file. Set them as settings (environment variables) of the host, or in secrets.json
//      next to this file: {"TELEGRAM_TOKEN": "...", "TELEGRAM_CHAT_ID": "...", "API_KEY": "...", "PORT": 15688}
//      Optional: "HTTPS": true encrypts the connection to GitHub (then the GitHub secrets WISPBYTE_URL = https://…
//      and WISPBYTE_FINGERPRINT are needed). Without it everything works as before (http).
function readJson(file, fallback) {
    try { return JSON.parse(fs.readFileSync(path.join(__dirname, file), 'utf8')); } catch (e) {
        if (e.code !== 'ENOENT') console.error(`⚠️ ${file} could not be read (${e.message}). Check commas and quotes.`);
        return fallback;
    }
}
const fileSecrets = readJson('secrets.json', {});
const pick = name => process.env[name] || fileSecrets[name];
const TELEGRAM_TOKEN = pick('TELEGRAM_TOKEN');
const TELEGRAM_CHAT_ID = pick('TELEGRAM_CHAT_ID');
const API_KEY = pick('API_KEY');
const PORT = Number(pick('PORT') || 15688);
const USE_HTTPS = String(pick('HTTPS') || '').toLowerCase() === 'true';
// The topics (tabs) of the bot chat: WhatsApp alerts go into "Live alerts". Read from GitHub, no setting needed.
const TOPICS_URL = 'https://raw.githubusercontent.com/tetik33/padel-watch/main/state/topics.json';
let alertsTopic = null;
async function refreshTopic() {
    try {
        const r = await axios.get(TOPICS_URL + '?t=' + Date.now(), { timeout: 15000 });
        const id = r.data && r.data.alerts;
        alertsTopic = /^\d+$/.test(String(id)) ? Number(id) : null;
    } catch (e) { /* keep the last known topic */ }
}
if (!TELEGRAM_TOKEN || !TELEGRAM_CHAT_ID || !API_KEY || String(API_KEY).length < 24) {
    console.error('Missing settings: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID and API_KEY (at least 24 characters) are required.');
    process.exit(1);
}

// Optional: settings.json (quiet hours, filters). Read again for every message, so edits apply without a restart.
const loadSettings = () => core.normalizeSettings(readJson('settings.json', {}));
// Invite links of your groups (jid -> link) live in group_links.json on the server, not in the code.
// group_links.json: keys are group ids ("...@g.us") or group names; values are the invite links.
const LINKS = core.splitLinks(readJson('group_links.json', {}));
console.log(`Group links loaded: ${Object.keys(LINKS.byJid).length} by id, ${Object.keys(LINKS.byName).length} by name`);

const DATA_FILE = path.join(__dirname, 'active_messages.json');
let activeMessages = readJson('active_messages.json', {});
const recent = [];                  // recent posts for duplicate detection
const groupNames = new Map();       // jid -> { name, at }
let waState = 'reconnecting';       // connected | reconnecting | logged_out
let downSince = Date.now();

function saveActive() {
    const tmp = DATA_FILE + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(activeMessages, null, 2));
    fs.renameSync(tmp, DATA_FILE);
}

// The last Telegram answer: shown in the bot's problems when Telegram refuses (e.g. an old bot token here).
const tgHealth = { okAt: null, errorAt: null, error: '' };
let tgLastError = '';                  // why the last Telegram call failed (for tgDelete)
async function tgRequest(method, data, useTopic = true) {
    if (useTopic && method === 'sendMessage' && alertsTopic) data = { ...data, message_thread_id: alertsTopic };
    const again = data._again; if (again) { data = { ...data }; delete data._again; }
    try {
        const res = await axios.post(`https://api.telegram.org/bot${TELEGRAM_TOKEN}/${method}`, data, { timeout: 15000 });
        tgHealth.okAt = new Date().toISOString();
        return res.data.result;
    } catch (e) {
        const why = e.response && e.response.data ? String(e.response.data.description || '') : e.message;
        tgLastError = why;
        if (useTopic && /thread/i.test(why) && !again) {      // the topic was made new: read its number, try once more
            await refreshTopic();
            const retry = { ...data, _again: true };
            delete retry.message_thread_id;
            if (alertsTopic) return tgRequest(method, retry, true);
        }
        // Not Telegram refusing us: a message already gone, unchanged, or too old to delete (handled in tgDelete).
        if (!/message to (edit|delete) not found|not modified|can't be deleted/i.test(why)) {
            tgHealth.errorAt = new Date().toISOString();
            tgHealth.error = why.slice(0, 120);
        }
        if (data.message_thread_id && /thread|topic/i.test(why)) {     // topic broken: the normal chat instead
            const rest = { ...data }; delete rest.message_thread_id;
            return tgRequest(method, rest, false);
        }
        console.error(`Telegram ${method} failed:`, why);
        return null;
    }
}
const queuedEntries = () => Object.values(activeMessages).filter(e => e.queued);

// Padel posts the filter did NOT send, with the reason (no phone numbers, no names): ignored.json, newest 200.
const IGNORED_FILE = path.join(__dirname, 'ignored.json');
function logIgnored(text, group, reason) {
    try {
        const list = readJson('ignored.json', []);
        list.push({ at: new Date().toISOString().slice(0, 16), group, reason, text: String(text).slice(0, 600) });
        fs.writeFileSync(IGNORED_FILE, JSON.stringify(list.slice(-200), null, 1));
    } catch (e) { console.error('Could not save ignored.json:', e.message); }
}

// Telegram lets a bot delete a message only for 48 hours. An older one is shortened to one line instead.
async function tgDelete(messageId) {
    const done = await tgRequest('deleteMessage', { chat_id: TELEGRAM_CHAT_ID, message_id: messageId });
    if (done || !/can't be deleted/i.test(tgLastError)) return;
    await tgRequest('editMessageText', { chat_id: TELEGRAM_CHAT_ID, message_id: messageId, parse_mode: 'HTML',
                                          text: '⌛ <i>This request is over.</i>' });
}

// Alerts Telegram did not take (offline, wrong token…): sent again every minute, nothing is lost.
async function retryPending() {
    for (const entry of Object.values(activeMessages).filter(e => e.pending)) {
        const res = await tgRequest('sendMessage', {
            chat_id: TELEGRAM_CHAT_ID, parse_mode: 'HTML', disable_web_page_preview: true,
            text: core.buildTelegramMessage({ senderName: entry.sender, groupName: entry.group, inviteLink: core.resolveLink(entry.link, entry.jid, entry.group, LINKS), text: entry.text, also: core.enrichEntry(entry, LINKS).also, needed: entry.needed })
        });
        if (!res) {
            entry.tries = (entry.tries || 0) + 1;
            // The token or the network: every post fails, try again next minute. Anything else (this one post):
            // give up after 10 tries, so one bad post never blocks the others.
            if (/unauthorized|not found|timeout|ENOTFOUND|ECONN|EAI_AGAIN|socket/i.test(tgHealth.error)) return;
            if (entry.tries >= 10) { delete entry.pending; saveActive(); console.error('Gave up on a post Telegram does not take.'); }
            continue;
        }
        entry.tgMessageId = res.message_id;
        entry.tgSentAt = new Date().toISOString();
        delete entry.pending;
        saveActive();
        console.log('📨 Sent a request that Telegram had refused before.');
    }
}

// Requests that are over, or whose Telegram message is 45 hours old, are removed here and their Telegram
// messages are deleted (Telegram allows deleting for 48 hours only).
async function purge() {
    const removed = core.purgeExpired(activeMessages, Math.floor(Date.now() / 1000));
    const over = new Set([...core.pastIds(activeMessages, Date.now()),            // the game day is over
                          ...core.shownTooLongIds(activeMessages, Date.now())]);  // shown for 2 days
    for (const id of over) {
        removed.push([id, activeMessages[id]]);
        delete activeMessages[id];
    }
    for (const [, entry] of removed) {
        if (entry.tgMessageId && !core.stillShared(activeMessages, entry.tgMessageId)) {
            await tgDelete(entry.tgMessageId);
        }
    }
    saveActive();
    if (removed.length) console.log(`Removed ${removed.length} request(s) that are over.`);
}

// After the quiet hours: everything that arrived meanwhile goes out as ONE message.
async function flushQueue() {
    const s = loadSettings();
    if (core.isQuiet(Date.now(), s.quietFrom, s.quietTo)) return;
    const queued = queuedEntries();
    if (!queued.length) return;
    queued.sort((a, b) => a.timestamp - b.timestamp);
    const res = await tgRequest('sendMessage', {
        chat_id: TELEGRAM_CHAT_ID, parse_mode: 'HTML', disable_web_page_preview: true, text: core.buildDigest(queued.map(e => core.enrichEntry(e, LINKS)))
    });
    if (!res) return;                                  // try again next minute
    const at = new Date().toISOString();
    for (const e of queued) { e.tgMessageId = res.message_id; e.tgSentAt = at; e.queued = false; e.digest = true; }
    saveActive();
    console.log(`Sent digest with ${queued.length} request(s).`);
}

async function groupName(sock, jid) {
    const cached = groupNames.get(jid);
    if (cached && Date.now() - cached.at < 3600 * 1000) return cached.name;
    try {
        const meta = await sock.groupMetadata(jid);
        const name = meta.subject || 'Unknown Group';
        groupNames.set(jid, { name, at: Date.now() });
        return name;
    } catch (e) {
        return cached ? cached.name : 'Group (No Name)';
    }
}

// ---- Backup of the WhatsApp login (auth_info): once a day, the 3 newest are kept ----
function backupAuth() {
    try {
        if (waState !== 'connected') return;                      // never copy a broken session
        const root = path.join(__dirname, 'backup');
        const name = 'auth_info_' + new Date().toISOString().slice(0, 10).replace(/-/g, '');
        const dest = path.join(root, name);
        if (fs.existsSync(dest)) return;
        fs.mkdirSync(root, { recursive: true });
        fs.cpSync(path.join(__dirname, 'auth_info'), dest, { recursive: true });
        for (const old of core.backupsToDelete(fs.readdirSync(root), 3)) fs.rmSync(path.join(root, old), { recursive: true, force: true });
        console.log('Backup of auth_info saved:', name);
    } catch (e) { console.error('Backup failed:', e.message); }
}

async function startBot() {
    const { version } = await fetchLatestWaWebVersion({});
    const { state, saveCreds } = await useMultiFileAuthState('auth_info');

    const sock = makeWASocket({
        version, auth: state, printQRInTerminal: false, browser: Browsers.ubuntu('Chrome'),
        syncFullHistory: false, defaultQueryTimeoutMs: 60000, logger: P({ level: 'silent' })
    });

    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', (update) => {
        const { connection, lastDisconnect, qr } = update;
        if (qr) qrcode.generate(qr, { small: true });
        if (connection === 'close') {
            const loggedOut = lastDisconnect?.error?.output?.statusCode === DisconnectReason.loggedOut;
            if (waState === 'connected') downSince = Date.now();
            waState = loggedOut ? 'logged_out' : 'reconnecting';
            if (loggedOut) console.error('WhatsApp logged this device out. Delete the auth_info folder and restart to scan the QR code again.');
            else setTimeout(() => startBot(), 5000);
        } else if (connection === 'open') {
            waState = 'connected';
            console.log('✅ WhatsApp Bot is successfully connected!');
            backupAuth();
        }
    });

    // One post (new, or an edited one that was not forwarded before): filters, duplicates, Telegram.
    async function handlePost(jid, id, text, senderName, senderJid, quotedId) {
        const settings = loadSettings();
        const nowMs = Date.now();
        if (!text) return;
        if (core.vacationActive(VACATION_TEXT, nowMs)) return;    // 🏖 vacation in the bot: posts are not sent

        // A short follow-up of the poster: "Voll" (alert removed) or "Noch 2" / "*2 Spieler" (count updated).
        const f = core.followUp(text);
        if (f) {
            let entry = quotedId && activeMessages[quotedId];
            let key = quotedId;
            if (!entry || (senderJid && entry.senderJid && entry.senderJid !== senderJid)) {   // not a reply: their newest post here
                const own = Object.entries(activeMessages).filter(([, e]) => e.jid === jid && senderJid && e.senderJid === senderJid
                    && nowMs / 1000 - e.timestamp < 6 * 3600).sort((a, b) => b[1].timestamp - a[1].timestamp)[0];
                [key, entry] = own || [null, null];
            }
            if (entry && (!senderJid || !entry.senderJid || entry.senderJid === senderJid)) {
                if (f.full) {
                    console.log('✅ Game is full: alert removed.');
                    await removeEntry(key);
                } else {
                    entry.needed = f.needed;
                    await refreshTelegram(entry);
                    saveActive();
                    console.log(`🔢 Still needed: ${f.needed}.`);
                }
                return;
            }
        }

        const reason = core.skipReason(text, { ...settings, urgent: core.urgentWindow(URGENT_TEXT, nowMs) }, nowMs);
        if (reason) {
            const p = core.parsePost(text, nowMs);
            if (reason !== 'no player request' || p.place || p.level || p.time) logIgnored(text, await groupName(sock, jid), reason);
            return;
        }

        // The same game posted again by the same person (also hours later): update the alert, no second one.
        const again = Object.values(activeMessages).find(e => senderJid && e.senderJid === senderJid && core.sameGame(e.text, text, nowMs));
        if (again) {
            again.text = text;
            again.needed = core.neededCount(text) || again.needed;
            await refreshTelegram(again);
            saveActive();
            console.log('🔁 Posted again: alert updated.');
            return;
        }

        const gName = await groupName(sock, jid);
        const inviteLink = core.resolveLink('', jid, gName, LINKS);
        if (!inviteLink) console.log(`ℹ️ No invite link for group ${jid} (${gName}): add it to group_links.json`);

        // Same post (or nearly the same) already seen in another group: add the group to the first message.
        const clean = core.cleanText(text);
        const dup = core.findDuplicate(recent, clean, nowMs, settings.similarity);
        if (dup) {
            const first = activeMessages[dup.id];
            if (first && first.group !== gName && !(first.also || []).some(g => g.name === gName)) {
                first.also = (first.also || []).concat([{ name: gName, link: inviteLink, jid }]);
                await refreshTelegram(first);
                saveActive();
            }
            console.log('🛑 Duplicate: added the group to the first message.');
            return;
        }
        recent.push({ at: nowMs, id, clean, tokens: core.tokens(clean) });

        const entry = { tgMessageId: null, sender: senderName, senderJid, group: gName, jid, text, link: inviteLink, also: [], timestamp: Math.floor(nowMs / 1000) };
        if (core.isQuiet(nowMs, settings.quietFrom, settings.quietTo)) {
            entry.queued = true;                       // sent in the morning digest
            activeMessages[id] = entry;
            saveActive();
            console.log('🌙 Quiet hours: request saved for the digest.');
            return;
        }
        console.log('🚀 Forwarding to Telegram...');
        const tgRes = await tgRequest('sendMessage', {
            chat_id: TELEGRAM_CHAT_ID, parse_mode: 'HTML', disable_web_page_preview: true,
            text: core.buildTelegramMessage({ senderName, groupName: gName, inviteLink, text })
        });
        if (tgRes) { entry.tgMessageId = tgRes.message_id; entry.tgSentAt = new Date().toISOString(); }
        else { entry.pending = true; console.log('⏳ Telegram did not take it: sent again in a minute.'); }
        activeMessages[id] = entry;
        saveActive();
    }

    // The Telegram message of a request shows the newest text and all groups.
    async function refreshTelegram(entry) {
        if (!entry.tgMessageId || entry.digest || entry.queued || entry.pending) return;
        await tgRequest('editMessageText', {
            chat_id: TELEGRAM_CHAT_ID, message_id: entry.tgMessageId, parse_mode: 'HTML', disable_web_page_preview: true,
            text: core.buildTelegramMessage({ senderName: entry.sender, groupName: entry.group, inviteLink: core.resolveLink(entry.link, entry.jid, entry.group, LINKS), text: entry.text, also: core.enrichEntry(entry, LINKS).also, needed: entry.needed })
        });
    }

    async function removeEntry(id) {
        const entry = activeMessages[id];
        if (!entry) return;
        delete activeMessages[id];
        if (entry.tgMessageId && !core.stillShared(activeMessages, entry.tgMessageId)) {
            await tgDelete(entry.tgMessageId);
        }
        saveActive();
    }

    sock.ev.on('messages.upsert', async (m) => {
        if (m.type !== 'notify') return;                       // only new messages, not history
        for (const msg of m.messages) {                        // every message of the batch, not only the first
            try {
                if (!msg.message || msg.key.fromMe) continue;
                const jid = msg.key.remoteJid || '';
                if (!jid.endsWith('@g.us')) continue;          // groups only: private chats are never read
                const change = core.changeOf(msg.message);
                if (change && change.deleted) {                // deleted in WhatsApp: delete in Telegram too
                    await removeEntry(change.id);
                    continue;
                }
                if (change) {                                  // edited post
                    const entry = activeMessages[change.id];
                    if (entry) {
                        entry.text = change.text;
                        await refreshTelegram(entry);
                        saveActive();
                        console.log('✏️ Edited post: Telegram message updated.');
                    } else {
                        await handlePost(jid, change.id, change.text, msg.pushName || 'Unknown', msg.key.participant || '');
                    }
                    continue;
                }
                // text, or the caption of a photo / video (also in groups with disappearing messages)
                const ctx = (core.unwrap(msg.message).extendedTextMessage || {}).contextInfo || {};
                await handlePost(jid, msg.key.id, core.messageText(msg.message), msg.pushName || 'Unknown', msg.key.participant || '', ctx.stanzaId || null);
            } catch (e) {
                console.error('Could not handle a message:', e.message);
            }
        }
    });

    sock.ev.on('messages.update', async (updates) => {
        for (const update of updates) {
            try {
                if (update.update.messageStubType === 1 || update.update.message === null) await removeEntry(update.key.id);
            } catch (e) {
                console.error('Could not handle a deleted message:', e.message);
            }
        }
    });
}

// The web address read by the Telegram listener: every request must carry a valid signature (see core.js),
// and the connection is encrypted (HTTPS) with a certificate made here once (tls_key.pem + tls_cert.pem).
let iphone = readJson('iphone.json', null);      // the iPhone's last Padelzone check
const onIphone = (kind, nowMs, v) => {
    iphone = { at: new Date(nowMs).toISOString(), kind, v: v || null };
    try { fs.writeFileSync(path.join(__dirname, 'iphone.json'), JSON.stringify(iphone)); } catch (e) { /* not important */ }
};
// The stamp of each file here (compared by the bot with versions.txt: a file not uploaded shows in Status).
const FILES = {};
for (const f of ['core.js', 'index.js']) {
    try {
        const data = fs.readFileSync(path.join(__dirname, f)).toString('latin1').replace(/\r/g, '');
        FILES[f] = require('crypto').createHash('sha256').update(Buffer.from(data, 'latin1')).digest('hex').slice(0, 8);
    } catch (e) { /* unknown */ }
}
const info = () => ({ files: FILES, whatsapp: waState, queued: queuedEntries().length, iphone, telegram: tgHealth,
                      pending: Object.values(activeMessages).filter(e => e.pending).length });
const handler = core.createHandler(() => API_KEY, () => core.enrichAll(activeMessages, LINKS), undefined, info, onIphone);
function tlsFiles() {
    const keyFile = path.join(__dirname, 'tls_key.pem'), certFile = path.join(__dirname, 'tls_cert.pem');
    if (!fs.existsSync(keyFile) || !fs.existsSync(certFile)) {
        const made = core.makeSelfSignedCert();
        fs.writeFileSync(keyFile, made.key, { mode: 0o600 });
        fs.writeFileSync(certFile, made.cert);
        console.log('🔐 New HTTPS certificate made (tls_key.pem, tls_cert.pem). Keep tls_key.pem private.');
    }
    return { key: fs.readFileSync(keyFile), cert: fs.readFileSync(certFile, 'utf8') };
}
if (USE_HTTPS) {
    const tls = tlsFiles();
    https.createServer({ key: tls.key, cert: tls.cert }, handler).listen(PORT, () => {
        console.log(`📡 API Server listening on port ${PORT} (HTTPS, signed requests only)`);
        console.log(`🔐 Fingerprint for the GitHub secret WISPBYTE_FINGERPRINT: ${core.fingerprint(tls.cert)}`);
    });
} else {
    http.createServer(handler).listen(PORT, () => {
        console.log(`📡 API Server listening on port ${PORT} (NOT encrypted: "HTTPS" is false in secrets.json)`);
    });
}

// A crash of one handler must not stop the bridge.
process.on('unhandledRejection', e => console.error('Unhandled error:', e && e.message ? e.message : e));
process.on('uncaughtException', e => console.error('Uncaught error:', e && e.message ? e.message : e));

refreshTopic();
setInterval(refreshTopic, 6 * 3600 * 1000);

// The bot's Urgent search: while it is on, its days and times are sent too (read every 5 minutes).
let URGENT_TEXT = '';
async function refreshUrgent() {
    try {
        const r = await axios.get(TOPICS_URL.replace('topics.json', 'urgent_settings.txt') + '?t=' + Date.now(), { timeout: 15000 });
        URGENT_TEXT = String(r.data || '');
    } catch (e) { /* keep the last one */ }
    try {
        const v = await axios.get(TOPICS_URL.replace('topics.json', 'vacation.txt') + '?t=' + Date.now(), { timeout: 15000 });
        VACATION_TEXT = String(v.data || '');
    } catch (e) {
        if (e.response && e.response.status === 404) VACATION_TEXT = '';      // no vacation file: no vacation
    }
}
let VACATION_TEXT = '';
refreshUrgent();
setInterval(refreshUrgent, 5 * 60 * 1000);
purge();
setInterval(() => { purge().catch(e => console.error('Tidy failed:', e.message)); }, 10 * 60 * 1000);
setInterval(() => { flushQueue().catch(e => console.error('Digest failed:', e.message)); }, 60 * 1000);
setInterval(() => { retryPending().catch(e => console.error('Retry failed:', e.message)); }, 60 * 1000);
setInterval(backupAuth, 6 * 3600 * 1000);
// Connection lost for more than 15 minutes (not logged out): end the program, the host starts it again.
setInterval(() => {
    if (waState === 'reconnecting' && Date.now() - downSince > 15 * 60 * 1000) {
        console.error('No WhatsApp connection for 15 minutes: restarting.');
        process.exit(1);
    }
}, 60 * 1000);
setInterval(() => {
    console.log(`[Watchdog] WhatsApp: ${waState}. Active games: ${Object.keys(activeMessages).length}`);
}, 1000 * 60 * 60);

startBot();

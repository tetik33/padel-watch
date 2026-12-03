'use strict';
// The WhatsApp server program itself (index.js), with fake WhatsApp / Telegram: photo captions, edited and
// deleted posts, and the encrypted (HTTPS) address with the fingerprint the Telegram listener checks.
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const https = require('https');
const Module = require('module');

const SRC = path.join(__dirname, '..', 'backup', 'whatsapp_server');
const DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'wa-'));
for (const f of ['index.js', 'core.js']) fs.copyFileSync(path.join(SRC, f), path.join(DIR, f));
const core = require(path.join(DIR, 'core.js'));

// ---- fakes for the packages that only exist on the server
const handlers = {};
const posts = [];
let nextId = 500;
const fakes = {
    '@whiskeysockets/baileys': {
        default: () => ({ ev: { on: (name, fn) => { handlers[name] = fn; } }, groupMetadata: async () => ({ subject: 'Padel Wien' }) }),
        useMultiFileAuthState: async () => ({ state: {}, saveCreds: () => {} }),
        fetchLatestWaWebVersion: async () => ({ version: [2, 3000, 1] }),
        DisconnectReason: { loggedOut: 401 },
        Browsers: { ubuntu: () => ['Ubuntu', 'Chrome', '1'] },
    },
    'qrcode-terminal': { generate: () => {} },
    pino: () => ({}),
    axios: { post: async (url, data) => { posts.push({ method: url.split('/').pop(), data }); return { data: { result: { message_id: nextId++ } } }; },
             get: async (url) => ({ data: url.includes('topics.json') ? { alerts: 55, week: 56 } : {} }) },
};
const realLoad = Module._load;
Module._load = function (request, parent, isMain) {
    return Object.prototype.hasOwnProperty.call(fakes, request) ? fakes[request] : realLoad.apply(this, arguments);
};
const KEY = 'k'.repeat(32);
Object.assign(process.env, { TELEGRAM_TOKEN: 't', TELEGRAM_CHAT_ID: '1', API_KEY: KEY, PORT: '0', HTTPS: 'true' });

// quiet hours off, so posts are forwarded at once
fs.writeFileSync(path.join(DIR, 'settings.json'), JSON.stringify({ quiet_from: 5, quiet_to: 5 }));
const listen = require('net').Server.prototype.listen;
let server;
require('net').Server.prototype.listen = function (port, cb) { server = this; return listen.call(this, 0, cb); };
const log = console.log; console.log = () => {};
require(path.join(DIR, 'index.js'));
console.log = log;

const wait = ms => new Promise(r => setTimeout(r, ms));
const upsert = (id, message, who = 'anna@s.whatsapp.net') => handlers['messages.upsert']({ type: 'notify', messages: [{ key: { id, remoteJid: '123@g.us', fromMe: false, participant: who }, pushName: 'Anna', message }] });
const reply = (id, to, text, who) => upsert(id, { extendedTextMessage: { text, contextInfo: { stanzaId: to } } }, who);

(async () => {
    for (let i = 0; i < 50 && !handlers['messages.upsert']; i++) await wait(20);
    assert(handlers['messages.upsert'], 'the program listens to WhatsApp');

    // a photo with a caption, in a group with disappearing messages
    await upsert('P1', { ephemeralMessage: { message: { imageMessage: { caption: 'Suche 1 Spieler Samstag 18 Uhr' } } } });
    const sent = posts.filter(p => p.method === 'sendMessage');
    assert.strictEqual(sent.length, 1, 'photo caption is forwarded');
    assert(sent[0].data.text.includes('Suche 1 Spieler Samstag'), 'caption text is in the Telegram message');
    assert(sent[0].data.text.startsWith('🟫 <b>WHATSAPP · PLAYER WANTED</b>'), 'new layout');
    assert.strictEqual(sent[0].data.message_thread_id, 55, 'posted into the Live alerts topic');

    // the post is edited in WhatsApp -> the Telegram message is edited
    await upsert('E1', { protocolMessage: { type: 14, key: { id: 'P1' }, editedMessage: { conversation: 'Suche 2 Spieler Samstag 18 Uhr' } } });
    const edit = posts.find(p => p.method === 'editMessageText');
    assert(edit && edit.data.text.includes('Suche 2 Spieler') && edit.data.message_id === 500, 'edited text shown in Telegram');

    // an edit of a post that did not count before, but counts now -> forwarded as a new request
    await upsert('E2', { editedMessage: { message: { protocolMessage: { type: 14, key: { id: 'P2' }, editedMessage: { conversation: 'Wer hat Zeit? Suche Ersatz Sonntag' } } } } });
    assert.strictEqual(posts.filter(p => p.method === 'sendMessage').length, 2, 'edited post that now matches is forwarded');

    // deleted in WhatsApp -> deleted in Telegram
    await upsert('D1', { protocolMessage: { type: 0, key: { id: 'P1' } } });
    assert(posts.some(p => p.method === 'deleteMessage' && p.data.message_id === 500), 'deleted post removed from Telegram');
    const active = JSON.parse(fs.readFileSync(path.join(DIR, 'active_messages.json'), 'utf8'));
    assert(!active.P1 && active.P2, 'saved list follows the changes');

    // follow-ups of the poster (2026-11-29): "Noch 1" updates the count, a repost updates the alert, "Voll" removes it
    const before = posts.length;
    await upsert('G1', { conversation: 'Suche 3 Spieler\n📍 PD Süßenbrunn\n📅 Samstag\n⏰ 18:00 - 20:00\n🎯 Level: Low Adv.' });
    const g1 = posts.slice(before).find(p => p.method === 'sendMessage');
    assert(g1 && g1.data.text.includes('<u>3 needed</u>'), 'number of players in the first line');
    await reply('R1', 'G1', 'Noch 1');
    const upd = posts.slice(before).filter(p => p.method === 'editMessageText').pop();
    assert(upd && upd.data.text.includes('<u>1 still needed</u>'), '"Noch 1" updates the alert');
    await reply('R2', 'G1', 'voll', 'someone-else@s.whatsapp.net');
    assert(!posts.slice(before).some(p => p.method === 'deleteMessage'), 'only the poster can close it');
    const n = posts.filter(p => p.method === 'sendMessage').length;
    await upsert('G2', { conversation: 'Suche 3 Spieler\n📍 PD Süßenbrunn\n📅 Samstag\n⏰ 18:00 - 20:00\nBitte PN' });
    assert.strictEqual(posts.filter(p => p.method === 'sendMessage').length, n, 'the same game posted again: no second alert');
    await reply('R3', 'G1', 'Voll');
    assert(posts.slice(before).some(p => p.method === 'deleteMessage') && !JSON.parse(fs.readFileSync(path.join(DIR, 'active_messages.json'), 'utf8')).G1, '"Voll" removes the alert');
    // not sent: women only, tournaments, players looking for a game, weekday daytime -> ignored.json with the reason
    await upsert('N1', { conversation: 'Wir suchen eine Dame\n📍 Stadlau\n📅 Mi 9.12.\n⏰ 18-20h' });
    await upsert('N2', { conversation: 'Sucht jemand heute spontan einen Mitspieler? (low adv.) SB oder Dome' });
    await upsert('N3', { conversation: 'Suche 2 Spieler\n📍 Erdberg\n📅 Mittwoch 2.12.\n⏰ 10-12' });
    const ign = JSON.parse(fs.readFileSync(path.join(DIR, 'ignored.json'), 'utf8')).map(x => x.reason);
    assert.deepStrictEqual(ign, ['women only', 'player looking for a game', 'weekday before 17:00'], ign);
    // Telegram refuses: the request is kept and marked to be sent again
    const realPost = fakes.axios.post;
    fakes.axios.post = async () => { throw Object.assign(new Error('x'), { response: { data: { description: 'Unauthorized' } } }); };
    const elog = console.error; console.error = () => {};
    await upsert('T1', { conversation: 'Suche 1 Spieler Sonntag 19 Uhr Erdberg' });
    console.error = elog; fakes.axios.post = realPost;
    assert(JSON.parse(fs.readFileSync(path.join(DIR, 'active_messages.json'), 'utf8')).T1.pending, 'kept for the next try');
    // a message older than 48 hours cannot be deleted: it is shortened instead, and that is no Telegram problem
    await upsert('O1', { conversation: 'Suche 2 Spieler Sonntag 20 Uhr Erdberg' });
    const old = posts.filter(p => p.method === 'sendMessage').pop();
    const oldId = nextId - 1;
    fakes.axios.post = async (url, data) => {
        if (url.endsWith('/deleteMessage')) throw Object.assign(new Error('x'), { response: { data: { description: "Bad Request: message can't be deleted for everyone" } } });
        return realPost(url, data);
    };
    console.error = () => {};
    await upsert('D2', { protocolMessage: { type: 0, key: { id: 'O1' } } });
    console.error = elog; fakes.axios.post = realPost;
    assert(old && posts.some(p => p.method === 'editMessageText' && p.data.message_id === oldId && /over/.test(p.data.text)),
           'too old to delete: shortened to one line');

    // HTTPS: certificate made once, fingerprint matches, signed request answered
    for (let i = 0; i < 50 && !(server && server.address()); i++) await wait(20);
    const cert = fs.readFileSync(path.join(DIR, 'tls_cert.pem'), 'utf8');
    assert(fs.existsSync(path.join(DIR, 'tls_key.pem')), 'private key saved next to the program');
    const ts = String(Math.floor(Date.now() / 1000));
    const body = await new Promise((resolve, reject) => {
        const req = https.get({ host: '127.0.0.1', port: server.address().port, path: '/status', rejectUnauthorized: false,
            headers: { 'x-ts': ts, 'x-sig': core.signature(KEY, ts, '/status') } }, res => {
            const fp = res.socket.getPeerCertificate().fingerprint256;
            let d = ''; res.on('data', c => { d += c; }); res.on('end', () => resolve({ fp, status: res.statusCode, d }));
        });
        req.on('error', reject);
    });
    assert.strictEqual(body.status, 200);
    assert.strictEqual(body.fp, core.fingerprint(cert), 'the server shows the certificate of tls_cert.pem');
    assert(JSON.parse(body.d).activeGames >= 1);
    assert(!/can't be deleted/.test(JSON.parse(body.d).telegram.error), 'an old message is not reported as Telegram refusing');
    console.log('test_whatsapp_index OK');
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });

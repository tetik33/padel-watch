'use strict';
// The filter and the reading of posts, checked on posts written the way the padel groups write them.
const assert = require('assert');
const core = require('../backup/whatsapp_server/core');
const posts = require('./whatsapp_posts');
const s = core.normalizeSettings({});
const wrong = [];
for (const [name, now, want, text] of posts) {
    const why = core.skipReason(text, s, now);
    if ((why === null) !== (want === 'yes')) wrong.push(`${name}: ${why || 'sent'}`);
}
assert.deepStrictEqual(wrong, [], 'posts sent / not sent as expected');
const get = n => { const p = posts.find(x => x[0].startsWith(n + ' ')); return core.parsePost(p[3], p[1]); };
const day = p => new Date(p.day).toISOString().slice(5, 10);
// reading
assert.strictEqual(get(4).place, 'Padeldome Erdberg', 'the place ends at the next emoji');
assert.strictEqual(get(19).place, 'Padel ERDBERG Platz 6');
assert.strictEqual(get(5).place, 'Padeldome Alte Donau', 'a club named inside a sentence');
assert.strictEqual(get(5).level, 'low intermediate (C2)');
assert.strictEqual(get(9).level, 'Starter ++ bis Intermediate');
assert.strictEqual(get(1).level, '2 Low Advanced / 1 Mid-high adv', '"Level:" and the lines under it');
assert.strictEqual(get(34).level, 'Starterin ++');
assert.strictEqual(get(1).time, 'until 19');
assert.strictEqual(day(get(1)), '11-26', '"spontan jetzt" = today');
assert.strictEqual(day(get(30)), '11-30', '"Mo. 30.12." when 30.11 is the Monday');
assert.strictEqual(day(get(23)), '11-26', '"morgen, 26.11" without the last dot');
assert.strictEqual(day(get(31)), '12-06', '"Sonntag (6. Dez.)"');
assert.strictEqual(core.postTime('⏰ 20-22 oder 21-23'), '20–22 / 21–23', 'both options');
assert.strictEqual(core.postTime('⏰ 18-20h'), '18–20');
assert.strictEqual(core.postTime('Heute 7pm one spot left'), '19');
assert.strictEqual(core.postTime('Heute 20.11, 21-23'), '21–23', 'a date is not a time');
// how many are needed
assert.deepStrictEqual([3, 9, 13, 14, 15, 16, 26, 27, 8].map(n => get(n).needed), [null, 2, 3, 3, 2, 2, 2, 2, 3]);
// follow-ups
assert.deepStrictEqual(core.followUp('Voll'), { full: true });
assert.deepStrictEqual(core.followUp('voll'), { full: true });
assert.strictEqual(core.followUp('Gebucht wird sobald voll'), null, '"sobald voll" in a post is not "full"');
assert.deepStrictEqual(['Noch 2', 'noch 2', '1 noch', 'Noch 1', '*2 Spieler', 'Suchen noch 1 Person :)'].map(t => core.followUp(t).needed), [2, 2, 1, 1, 2, 1]);
assert.strictEqual(core.followUp('15,- € Platz ist bestellt 👍'), null);
// the alert: number of players in the first line, the brown square
const a = core.buildTelegramMessage({ senderName: 'A', groupName: 'G', inviteLink: '', text: posts.find(x => x[0].startsWith('17 '))[3], nowMs: posts.find(x => x[0].startsWith('17 '))[1], needed: 1 });
assert(a.startsWith('🟫 <b>WHATSAPP · PLAYER WANTED</b>\n<b>Sun 29.11 · 12–14 · Padeldome Süßenbrunn · <u>1 still needed</u></b>\nLevel high Advanced'), a);
// the same game posted again
assert(core.sameGame('Suche 3 Spieler\n📍 PD Süßenbrunn\n📅 02.12.2026\n🕒 16:30 - 18:30 Uhr', 'Low Advanced\nSuche 3 Spieler\n📍 PD Süßenbrunn\n📅 02.12.2026\n🕒 16:30 - 18:30 Uhr\nBitte PN', Date.UTC(2026, 10, 29, 12)));
assert(!core.sameGame('Suche 3 Spieler 02.12. 16:30', 'Suche 3 Spieler 02.12. 19:00', Date.UTC(2026, 10, 29, 12)));
// while the Urgent search is on, its days and times are sent too (here: Tuesday 10-12 on a weekday)
const now29 = Date.UTC(2026, 10, 29, 19, 0);
const urg = core.urgentWindow('on 2026-11-29T15:00:00+00:00 days=3 wd=1111111 from=7 to=21', now29);
const tue = 'Suche 2 Spieler\n📍 Erdberg\n📅 Dienstag 1.12.\n⏰ 10-12';
assert.strictEqual(core.skipReason(tue, s, now29), 'weekday before 17:00');
assert.strictEqual(core.skipReason(tue, { ...s, urgent: urg }, now29), null, 'urgent: sent');
assert.strictEqual(core.skipReason(tue.replace('Dienstag 1.12.', 'Freitag 4.12.'), { ...s, urgent: urg }, now29), 'weekday before 17:00', 'outside the urgent days');
assert.strictEqual(core.urgentWindow('off', now29), null);
assert.strictEqual(core.urgentWindow('on 2026-11-20T15:00:00+00:00 days=3', now29), null, 'older than 48 h: over');
// the iPhone reports its runs to the server
let got = null;
const h = core.createHandler(() => 'k'.repeat(30), () => ({}), () => now29, () => ({ iphone: got }), (kind, t) => { got = { kind, at: t }; });
const ts = String(Math.floor(now29 / 1000));
const call = (url, sigPath) => { let code; h({ method: 'GET', url, headers: { 'x-ts': ts, 'x-sig': core.signature('k'.repeat(30), ts, sigPath) } },
    { writeHead: c => { code = c; }, end: () => {} }); return code; };
assert.strictEqual(call('/iphone?kind=urgent', '/iphone'), 200);
assert.deepStrictEqual(got, { kind: 'urgent', at: now29 });
assert.strictEqual(call('/iphone?kind=urgent', '/other'), 401, 'needs the key');
// the iPhone says which file it runs; the status shows the server's own files
assert.strictEqual(call('/iphone?kind=check&v=0a1b2c3d', '/iphone'), 200);
let gotV = null;
const h2 = core.createHandler(() => 'k'.repeat(30), () => ({}), () => now29, () => ({ files: { 'core.js': 'abcd1234' } }), (k, t, v) => { gotV = v; });
let body = '';
h2({ method: 'GET', url: '/iphone?kind=check&v=0a1b2c3d', headers: { 'x-ts': ts, 'x-sig': core.signature('k'.repeat(30), ts, '/iphone') } }, { writeHead: () => {}, end: () => {} });
assert.strictEqual(gotV, '0a1b2c3d');
h2({ method: 'GET', url: '/status', headers: { 'x-ts': ts, 'x-sig': core.signature('k'.repeat(30), ts, '/status') } }, { writeHead: () => {}, end: b => { body = b; } });
assert.deepStrictEqual(JSON.parse(body).files, { 'core.js': 'abcd1234' });
// alerts that are over go: started more than 1 h ago, or no day and no time and older than 24 h (now: Sun 29.11 20:00)
const at = (h, m = 0) => Date.UTC(2026, 10, 29, h - 1, m) / 1000;
const act = {
    started: { text: 'Heute 18-19 noch 1 Spieler', timestamp: at(10) },
    later: { text: 'Heute 19:30 noch 1 Spieler', timestamp: at(10) },
    noDay: { text: 'Suche 1 Spieler 18 Uhr Erdberg', timestamp: at(11) },
    vague: { text: 'Wer spielt mit?', timestamp: at(19) },
    vagueOld: { text: 'Wer spielt mit?', timestamp: at(19) - 25 * 3600 },
    tomorrow: { text: 'Morgen 9 Uhr', timestamp: at(10) },
};
assert.deepStrictEqual(core.pastIds(act, now29).sort(), ['noDay', 'started', 'vagueOld']);
console.log('test_whatsapp_posts OK');

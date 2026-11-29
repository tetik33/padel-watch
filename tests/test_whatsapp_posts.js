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
console.log('test_whatsapp_posts OK');

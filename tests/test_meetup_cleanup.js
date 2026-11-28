// Meetup alerts disappear when the event date has passed (deleted within 48 hours, else shortened to one line),
// and go into the "Live alerts" topic.
const fs = require('fs'), assert = require('assert');
const src = fs.readFileSync('backup/meetup_google_script.gs', 'utf8');
const ev = (id, title, start) =>
  `BEGIN:VEVENT\r\nDTSTART;TZID=Europe/Vienna:${start}\r\nSUMMARY:${title}\r\nLOCATION:Padelzone (Wien)\r\n` +
  `URL:https://www.meetup.com/vienna-sports-meetup/events/${id}/\r\nUID:event_${id}@meetup.com\r\nEND:VEVENT\r\n`;
let ical = 'BEGIN:VCALENDAR\r\n' + ev(1001, 'Padel Monday', '20261130T180000') + 'END:VCALENDAR\r\n';
const props = { TELEGRAM_BOT_TOKEN: '123:ABC', TELEGRAM_CHAT_ID: '42' };
const calls = [];
let now = Date.UTC(2026, 10, 23, 12, 0), mid = 700;
const RealDate = Date;
class FakeDate extends RealDate { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } }
const sandbox = {
  Date: FakeDate,
  PropertiesService: { getScriptProperties: () => ({ getProperty: k => props[k] ?? null, setProperty: (k, v) => { props[k] = String(v); },
                       deleteProperty: k => { delete props[k]; }, getProperties: () => ({ ...props }) }) },
  UrlFetchApp: { fetch: (url, o) => {
    if (url.includes('api.telegram.org')) {
      calls.push({ method: url.split('/').pop(), ...o.payload });
      return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ ok: true, result: { message_id: ++mid } }) };
    }
    if (url.includes('topics.json')) return { getResponseCode: () => 200, getContentText: () => '{"alerts": 55, "week": 56}' };
    if (url.includes('/events/ical/')) return { getResponseCode: () => 200, getContentText: () => ical };
    return { getResponseCode: () => 200, getContentText: () => '' };
  } },
  GmailApp: { search: () => [] }, ScriptApp: {}, Logger: { log: () => {} }, ContentService: {},
  Utilities: { formatDate: (d, tz, f) => {
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
      .formatToParts(d).map(x => [x.type, x.value]));
    return f === 'yyyy-MM-dd' ? `${p.year}-${p.month}-${p.day}` : `${p.hour === '24' ? '00' : p.hour}:${p.minute}`; },
    getUuid: () => 'u' },
};
const api = new Function(...Object.keys(sandbox), src + '\nreturn { checkMeetup };')(...Object.values(sandbox));

api.checkMeetup();                                          // first run: one list message
assert.strictEqual(calls.length, 1);
assert.strictEqual(calls[0].message_thread_id, '55', 'Meetup posts into the Live alerts topic');
// two new events appear in the calendar: one tomorrow, one next week
ical = 'BEGIN:VCALENDAR\r\n' + ev(1001, 'Padel Monday', '20261130T180000') + ev(1002, 'Padel Tuesday', '20261124T190000') +
       ev(1003, 'Padel Sunday', '20261129T100000') + 'END:VCALENDAR\r\n';
now += 31 * 60000; calls.length = 0;
api.checkMeetup();
assert.strictEqual(calls.length, 2, 'two alerts');
assert(calls.every(c => c.method === 'sendMessage' && !c.text.includes('€')), 'no price');
const tue = JSON.parse(props.ev_1002).tg, sun = JSON.parse(props.ev_1003).tg;
assert(tue && sun, 'message ids remembered');
// Wednesday morning: Tuesday's event is over, its alert is less than 48 h old -> deleted
now = Date.UTC(2026, 10, 25, 7, 0); calls.length = 0;
api.checkMeetup();
assert(calls.some(c => c.method === 'deleteMessage' && c.message_id == tue), 'past event alert deleted');
assert(!props.ev_1002 && props.ev_1003, 'only the past event is removed');
// Monday: Sunday's alert is older than 48 h -> shortened to one line
now = Date.UTC(2026, 10, 30, 7, 0); calls.length = 0;
api.checkMeetup();
const e = calls.find(c => c.method === 'editMessageText');
assert(e && e.message_id == sun && e.text.includes('<s>Padel Sunday</s>') && e.text.includes('over'), 'old alert shortened');
console.log('test_meetup_cleanup OK');

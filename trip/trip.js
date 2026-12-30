// Shows a live trip shared from MargRaksha10. The part of the link after "#"
// holds the trip's public key and the key that opens it. Browsers do not send
// that part to any server.
import * as maplibregl from './maplibre-gl.mjs';
import { words } from './words.js';

const RELAYS = ['relay.damus.io', 'nos.lol', 'relay.primal.net', 'nostr.mom', 'offchain.pub'];
const KIND = 30078;
const OLD_S = 5 * 60;

const lang = (navigator.languages || []).map((l) => l.slice(0, 2)).find((l) => words[l]) || 'en';
document.documentElement.lang = lang;
const say = (key, ...values) => {
  let text = words[lang][key];
  for (const v of values) text = text.replace('{}', () => v);
  return text;
};
const el = (id) => document.getElementById(id);
const show = (id, text) => { if (el(id).textContent !== text) el(id).textContent = text; };

const bytesOf = (text) => Uint8Array.from(
  atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
const hex = (bytes) => [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');

let news = null, newest = 0, map = null, car = null, goal = null, moved = false, opener, author;
const sockets = new Map();

function plain(title, note = '') {
  document.body.classList.add('bare');
  document.body.classList.remove('help');
  show('title', title); show('note', note);
  for (const id of ['arrive', 'where', 'seen']) show(id, '');
}

function span(seconds) {
  const m = Math.max(1, Math.round(seconds / 60));
  return m < 60 ? say('min', m) : say('hour', Math.floor(m / 60), m % 60);
}

function clock(seconds) {
  return new Date(seconds * 1000).toLocaleTimeString(lang === 'en' ? 'en-IN' : lang + '-IN',
    { hour: 'numeric', minute: '2-digit' });
}

function draw() {
  if (!news) {
    const open = [...sockets.values()].some((s) => s.answered);
    if (open) plain(say('none')); else plain(say(navigator.onLine ? 'wait' : 'offline'));
    return;
  }
  if (news.end) {
    document.body.classList.toggle('good', news.end === 'arrived');
    plain(say(news.end === 'arrived' ? 'arrived' : 'ended'), clock(news.t));
    return;
  }
  document.body.classList.remove('bare');
  document.body.classList.toggle('help', !!news.help);
  const age = Date.now() / 1000 - news.t, old = age > OLD_S;
  show('title', news.help ? say('help') : news.to ? say('going', news.to) : say('driving'));
  show('arrive', news.eta && !old ? say('eta', clock(news.eta)) : '');
  show('where', news.near ? say('near', news.near) : '');
  show('seen', age < 60 ? say('now') : say('ago', span(age)));
  el('seen').classList.toggle('old', old);
  const still = news.stopped ? news.t - news.stopped : 0;
  show('note', old ? say('quiet') : still > 120 ? say('stopped', span(still)) : '');
  place(old);
}

function place(old) {
  const at = [news.at[1], news.at[0]];
  if (!map) {
    map = new maplibregl.Map({
      container: 'map', center: at, zoom: 14, attributionControl: { compact: true },
      style: 'https://tiles.openfreemap.org/styles/liberty',
      transformRequest: (url) => ({ url, referrerPolicy: 'no-referrer' }),
    });
    // What is an official border differs between countries.
    map.on('styledata', () => {
      for (const l of map.getStyle()?.layers ?? []) {
        if (l['source-layer'] === 'boundary') map.removeLayer(l.id);
      }
    });
    map.on('dragstart', () => { moved = true; });
    const dot = document.createElement('div');
    dot.className = 'car';
    car = new maplibregl.Marker({ element: dot }).setLngLat(at).addTo(map);
  }
  car.getElement().classList.toggle('old', old);
  car.setLngLat(at);
  if (news.toAt) {
    const to = [news.toAt[1], news.toAt[0]];
    if (!goal) {
      const flag = document.createElement('div');
      flag.className = 'goal'; flag.textContent = '🏁';
      goal = new maplibregl.Marker({ element: flag, anchor: 'bottom-left' }).setLngLat(to).addTo(map);
    }
    goal.setLngLat(to);
  } else if (goal) { goal.remove(); goal = null; }
  if (!moved && !map.getBounds().contains(at)) map.easeTo({ center: at });
  else if (!moved) map.easeTo({ center: at, duration: 800 });
}

async function take(note) {
  // Only who has the link's key could lock this, so opening it proves it.
  if (note.pubkey !== author || note.kind !== KIND || note.created_at <= newest) return;
  try {
    const all = bytesOf(note.content);
    const text = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: all.slice(0, 12) }, opener, all.slice(12));
    const read = JSON.parse(new TextDecoder().decode(text));
    if (note.created_at <= newest || !(read.end || Array.isArray(read.at))) return;
    newest = note.created_at; news = read;
    draw();
  } catch (e) { /* Not from this trip. */ }
}

function listen(host, delay = 1000) {
  const socket = new WebSocket('wss://' + host);
  sockets.set(host, socket);
  let next = delay;
  socket.onopen = () => {
    next = 1000;
    socket.send(JSON.stringify(['REQ', 'trip', { authors: [author], kinds: [KIND], '#d': ['trip'] }]));
  };
  socket.onmessage = (m) => {
    let said; try { said = JSON.parse(m.data); } catch (e) { return; }
    if (said[0] === 'EVENT') take(said[2]);
    if (said[0] === 'EOSE') { socket.answered = true; setTimeout(draw, 1500); }
  };
  // The end is final; until then, keep looking.
  socket.onclose = () => {
    socket.answered = false;
    if (!news?.end) setTimeout(() => listen(host, Math.min(next * 2, 60000)), next);
  };
}

async function begin() {
  const [a, b] = location.hash.slice(1).split('.');
  try {
    author = hex(bytesOf(a));
    const key = bytesOf(b);
    if (author.length !== 64 || key.length !== 32) throw 0;
    if (!crypto?.subtle) { plain(say('old')); return; }
    opener = await crypto.subtle.importKey('raw', key, 'AES-GCM', false, ['decrypt']);
  } catch (e) { plain(say('bad')); return; }
  draw();
  for (const host of RELAYS) listen(host);
  setInterval(draw, 15000);
  addEventListener('hashchange', () => location.reload());
}
begin();

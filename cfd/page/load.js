/* 把網頁裡的模組載進 Node（做法和 cfd/bt_lib.js 的 loadPage 相同，多回傳 Exp） */
'use strict';
const fs = require('fs'), vm = require('vm');
module.exports = function load(file) {
  const html = fs.readFileSync(file, 'utf8'), a = html.indexOf('<script>'), b = html.lastIndexOf('</script>'), js = html.slice(a + 8, b), cut = js.search(/\/\* =+ IG 報價/);
  if (a < 0 || b < 0 || cut < 0) throw new Error('page layout changed');
  const store = {}, box = { console, Intl, Math, JSON, Map, Set, Array, Object, Number, String, isFinite, isNaN, parseFloat, parseInt, Promise, Symbol, Error, Date, URL, AbortController, encodeURIComponent, decodeURIComponent, setTimeout, clearTimeout,
    localStorage: { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; } }, performance: { now: () => Date.now() }, fetch: () => Promise.reject(new Error('no network in tests')) };
  box.globalThis = box; vm.createContext(box); vm.runInContext(js.slice(0, cut), box, { filename: file });
  return { E: box.Engine, Track: box.Track, Sim: box.Sim, Mkt: box.Mkt, BT: box.BT, Data: box.Data, Exp: box.Exp, src: js };
};

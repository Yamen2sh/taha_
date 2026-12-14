/* node --test halaqat/tests_js/theme.test.js */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/halaqat/js/theme.js'), 'utf8');

function setup({initial = null, systemDark = false, blocked = false} = {}) {
  const attrs = {}, buttonAttrs = {}, handlers = {}, windowHandlers = {};
  let stored = initial, mediaHandler, clicked;
  const icon = {textContent: ''};
  const button = {
    setAttribute: (name, value) => { buttonAttrs[name] = value; },
    querySelector: () => icon,
    addEventListener: (name, fn) => { if (name === 'click') clicked = fn; },
  };
  const meta = {setAttribute: (name, value) => { meta[name] = value; }};
  const media = {matches: systemDark, addEventListener: (_, fn) => { mediaHandler = fn; }};
  const document = {
    documentElement: {setAttribute: (k, v) => { attrs[k] = v; }, getAttribute: k => attrs[k]},
    getElementById: () => meta,
    querySelectorAll: () => [button],
    addEventListener: (name, fn) => { handlers[name] = fn; },
  };
  const window = {matchMedia: () => media, addEventListener: (name, fn) => { windowHandlers[name] = fn; }};
  const localStorage = {
    getItem: () => { if (blocked) throw Error('blocked'); return stored; },
    setItem: (_, value) => { if (blocked) throw Error('blocked'); stored = value; },
  };
  vm.runInNewContext(source, {document, window, localStorage});
  handlers.DOMContentLoaded();
  return {attrs, buttonAttrs, icon, meta, media, click: () => clicked(),
    system: dark => { media.matches = dark; mediaHandler({matches: dark}); },
    storage: value => windowHandlers.storage({key:'taha-theme', newValue:value}),
    get stored() { return stored; }};
}

test('يتبع مظهر الجهاز أولاً ثم يحفظ اختيار المستخدم ويحدّث تسمية الزر', () => {
  const t = setup({systemDark:true});
  assert.equal(t.attrs['data-theme'], 'dark');
  assert.equal(t.buttonAttrs['aria-pressed'], 'true');
  assert.equal(t.buttonAttrs['aria-label'], 'تفعيل الوضع النهاري');
  assert.equal(t.meta.content, '#171b1b');
  t.click();
  assert.equal(t.attrs['data-theme'], 'light');
  assert.equal(t.stored, 'light');
  assert.equal(t.buttonAttrs['aria-pressed'], 'false');
  t.system(true);
  assert.equal(t.attrs['data-theme'], 'light');
  assert.equal(setup({initial:t.stored, systemDark:true}).attrs['data-theme'], 'light');
});

test('يتابع إعداد الجهاز حتى يختار المستخدم ويستجيب لتغييرات التبويب الآخر', () => {
  const t = setup();
  t.system(true);
  assert.equal(t.attrs['data-theme'], 'dark');
  t.storage('light');
  assert.equal(t.attrs['data-theme'], 'light');
  t.storage(null);
  assert.equal(t.attrs['data-theme'], 'dark');
});

test('يعمل التبديل حتى لو كان التخزين المحلي محظوراً', () => {
  const t = setup({blocked:true});
  t.click();
  assert.equal(t.attrs['data-theme'], 'dark');
  assert.equal(t.buttonAttrs['aria-label'], 'تفعيل الوضع النهاري');
});

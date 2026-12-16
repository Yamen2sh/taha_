/* node --test halaqat/tests_js/theme.test.js */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/halaqat/js/theme.js'), 'utf8');

function setup({initial = null, initialPalette = null, systemDark = false, blocked = false} = {}) {
  const attrs = {}, buttonAttrs = {}, handlers = {}, windowHandlers = {};
  let stored = initial, storedPalette = initialPalette, mediaHandler, clicked, changed;
  const select = {value: '', addEventListener: (name, fn) => { if (name === 'change') changed = fn; }};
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
    querySelectorAll: selector => selector === '[data-palette-select]' ? [select] : [button],
    addEventListener: (name, fn) => { handlers[name] = fn; },
  };
  const window = {matchMedia: () => media, addEventListener: (name, fn) => { windowHandlers[name] = fn; }};
  const localStorage = {
    getItem: key => { if (blocked) throw Error('blocked'); return key === 'taha-palette' ? storedPalette : stored; },
    setItem: (key, value) => { if (blocked) throw Error('blocked'); if (key === 'taha-palette') storedPalette = value; else stored = value; },
  };
  vm.runInNewContext(source, {document, window, localStorage});
  handlers.DOMContentLoaded();
  return {attrs, buttonAttrs, icon, meta, media, click: () => clicked(),
    system: dark => { media.matches = dark; mediaHandler({matches: dark}); },
    storage: value => windowHandlers.storage({key:'taha-theme', newValue:value}),
    storagePalette: value => windowHandlers.storage({key:'taha-palette', newValue:value}),
    choosePalette: value => { select.value = value; changed(); },
    get storedPalette() { return storedPalette; },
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


test('اختيار اللون يحفظ مستقلاً عن الوضع الليلي ويُزامن التبويبات', () => {
  const t = setup({initialPalette:'purple', systemDark:true});
  assert.equal(t.attrs['data-palette'], 'purple');
  assert.equal(t.attrs['data-theme'], 'dark');
  t.choosePalette('green');
  assert.equal(t.attrs['data-palette'], 'green');
  assert.equal(t.storedPalette, 'green');
  t.click();
  assert.equal(t.attrs['data-theme'], 'light');
  assert.equal(t.attrs['data-palette'], 'green');
  t.storagePalette('brown');
  assert.equal(t.attrs['data-palette'], 'brown');
  t.storagePalette('invalid');
  assert.equal(t.attrs['data-palette'], 'navy');
  assert.equal(setup({initialPalette:'green'}).attrs['data-palette'], 'green');
});

test('يمكن تغيير اللون عند حظر التخزين', () => {
  const t = setup({blocked:true});
  t.choosePalette('purple');
  assert.equal(t.attrs['data-palette'], 'purple');
});

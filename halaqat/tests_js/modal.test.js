/* node --test halaqat/tests_js/modal.test.js */
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/halaqat/js/modal.js'), 'utf8');

function setup({embedded = false, online = true, supports = true} = {}) {
  let clickHandler, dialog, reloads = 0;
  const location = {href:'https://example.test/admin-panel/', origin:'https://example.test', pathname:'/admin-panel/', reload:() => reloads++};
  const window = {parent:{location:{href:''}}};
  const document = {
    documentElement: {classList:{contains: () => embedded}},
    getElementById: () => null,
    addEventListener: (name, fn) => { if (name === 'click') clickHandler = fn; },
    body: {appendChild: () => {}},
    createElement(tag) {
      if (tag === 'dialog') {
        const events = {}, strong = {textContent:''}, button = {};
        dialog = {
          classList:{toggle: (name, value) => { dialog[name] = value; }},
          setAttribute: () => {}, querySelector: s => s === 'button' ? button : strong,
          addEventListener: (name, fn) => {events[name] = fn;},
          appendChild: f => { dialog.frame = f; },
          showModal: () => {dialog.open = true;},
          close: () => { dialog.open = false; events.close(); },
        };
        return dialog;
      }
      const frame = {dataset:{}, hidden:false, contentDocument:{addEventListener: (_, fn) => {frame.submit = fn;}},
        addEventListener: (_, fn) => {frame.load = fn;}, remove: () => {frame.removed = true;}};
      return frame;
    },
  };
  const context = {document, window, location, navigator:{onLine:online}, URL};
  if (supports) context.HTMLDialogElement = function () {};
  vm.runInNewContext(source, context);
  return {
    get dialog() {return dialog;}, get reloads() {return reloads;}, window,
    click(href, contact = false, mods = {}) {
      const url = new URL(href, location.href);
      const a = {href:url.href, target:'', textContent:'الأرقام والأولوية',
        hasAttribute: x => x === 'data-contact-modal' && contact,
        getAttribute: () => href};
      const event = {target:{closest: () => a}, button:0, preventDefault:() => {event.prevented = true;}, ...mods};
      clickHandler(event); return event;
    },
  };
}

test('إدارة رقم الطالب تفتح نافذة، وصفحة الأرقام العامة لا تفتح نافذة', () => {
  const x = setup();
  assert.equal(x.click('/admin-panel/phones/').prevented, undefined);
  assert.equal(x.dialog, undefined);
  assert.equal(x.click('/students/7/contacts/', true).prevented, true);
  assert.equal(x.dialog.frame.src, '/students/7/contacts/');
  assert.equal(x.dialog.frame.name, 'taha-page-modal');
  assert.equal(x.dialog['contact-modal'], true);
});

test('المعاينة لا تحدّث الصفحة والأرقام تتحدث بعد التأكيد وإغلاق النافذة', () => {
  const x = setup();
  x.click('/students/7/contacts/', true);
  const first = x.dialog.frame;
  first.load(); first.submit({target:{method:'post'}, submitter:{name:'preview'}});
  x.dialog.close();
  assert.equal(x.reloads, 0);
  assert.equal(first.removed, true);
  x.click('/students/7/contacts/', true);
  assert.notEqual(x.dialog.frame, first);
  x.dialog.frame.load(); x.dialog.frame.submit({target:{method:'post'}, submitter:{name:'confirm'}});
  x.dialog.close();
  assert.equal(x.reloads, 1);
});

test('عند عدم دعم النوافذ أو انقطاع الشبكة يظل الرابط الاعتيادي متاحاً', () => {
  for (const opts of [{online:false}, {supports:false}]) {
    const x = setup(opts);
    assert.equal(x.click('/students/7/contacts/', true).prevented, undefined);
    assert.equal(x.dialog, undefined);
  }
});

test('داخل نافذتنا يذهب رابط صفحة أخرى إلى التطبيق الأم وليس إطار المعاينة الخارجي', () => {
  const x = setup({embedded:true});
  assert.equal(x.click('/students/7/profile/').prevented, true);
  assert.equal(x.window.parent.location.href, 'https://example.test/students/7/profile/');
});

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/halaqat/js/api_docs.js'), 'utf8');

test('Swagger uses local schema and sends CSRF only for same-origin writes', () => {
  let options;
  const document = {cookie: 'other=value; csrftoken=abc123',
    getElementById: () => ({dataset: {schemaUrl: '/api/docs/openapi.json'}})};
  const window = {location: {href: 'https://example.test/api/docs/', origin: 'https://example.test'}};
  vm.runInNewContext(source, {document, window, URL, SwaggerUIBundle: opt => {options = opt; return {};}});
  assert.equal(options.url, '/api/docs/openapi.json');
  assert.equal(options.validatorUrl, null);
  assert.equal(options.persistAuthorization, false);
  const request = (url, method) => options.requestInterceptor({url, method, headers:{}}).headers;
  assert.equal(request('/api/v1/teacher/circles/1/attendance/', 'POST')['X-CSRFToken'], 'abc123');
  assert.equal(request('/api/teacher-app/ping/', 'GET')['X-CSRFToken'], undefined);
  assert.equal(request('https://other.test/path', 'POST')['X-CSRFToken'], undefined);
});

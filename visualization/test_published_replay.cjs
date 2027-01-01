const {test} = require('node:test');
const assert = require('node:assert/strict');
const {DAY, SLOT} = require('./replay.js');
const {startReplay} = require('./replay-test-harness.cjs');

test('a published manifest loads the exact month object it references', async () => {
  const first = DAY + 12 * SLOT;
  const url = 'assets/2024-01.snapshot.json';
  const manifest = {
    months: [{id:'2024-01', first, last:first, url}],
    garages: ['A', 'Amelia'], firstSeen: {A:first}, days: [[DAY, 1]],
  };
  const app = await startReplay({manifest, files: {[url]: [[first, [1,10,0,0], null]]}});
  assert.equal(app.state().time, first);
  assert.equal(app.element('load-message').hidden, true);
});

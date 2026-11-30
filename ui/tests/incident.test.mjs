import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { incidents, radarState, summarize } from '../src/incident.ts';

function load(name) {
  return readFileSync(new URL(`../../traces/${name}.jsonl`, import.meta.url), 'utf8')
    .trim().split('\n').map(line => JSON.parse(line));
}
const resolved = load('resolved');
const escalated = load('escalated');

test('recovery proof uses the measured trace reference, including a real zero', () => {
  const run = summarize(resolved);
  assert.equal(run.status, 'RESOLVED');
  assert.equal(run.target, 'v1');
  assert.ok(run.before.value > 0);
  assert.equal(run.after.value, 0);
  assert.equal(run.confirmed, true);
  assert.equal(run.authorization, 'Policy authorized');
  assert.equal(run.category, 'Deployment regressions');
  assert.ok(run.elapsed > 0);
});

test('successful rollback is insufficient without independent measurement', () => {
  const records = resolved.filter(event => event.type !== 'observation' || event.status !== 'recovered');
  const run = summarize(records);
  assert.ok(run.applied);
  assert.equal(run.confirmed, false);
  assert.equal(run.after, undefined);
  assert.equal(radarState(true, false, 'RESOLVED', run.confirmed), 'UNCONFIRMED');
});

test('connection loss and emergency stop override active radar animation', () => {
  assert.equal(radarState(false, false, 'INVESTIGATING', false), 'DISCONNECTED');
  assert.equal(radarState(true, true, 'INVESTIGATING', false), 'KILLED');
  assert.equal(radarState(true, false, 'AWAITING_APPROVAL', false), 'AWAITING_APPROVAL');
});

test('history uses actual run records and classifies the logged injection', () => {
  const history = incidents([...resolved, ...escalated, ...load('killed')]);
  assert.equal(history.length, 3);
  const hostile = history.find(run => run.status === 'ESCALATED');
  assert.equal(hostile.category, 'Security-related inputs');
  assert.equal(hostile.applied, undefined);
  assert.equal(hostile.confirmed, false);
});

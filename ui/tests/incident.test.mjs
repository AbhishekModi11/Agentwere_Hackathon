import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { incidents, incidentGraph, incidentWorkflow, radarState, summarize } from '../src/incident.ts';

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

test('the five stages separate authorized rollback from measured recovery', () => {
  const steps = incidentWorkflow(summarize(resolved), true);
  assert.deepEqual(steps.map(step => step.label), ['Detect', 'Understand', 'Investigate', 'Recover', 'Verify']);
  assert.ok(steps.every(step => step.status === 'complete'));
  assert.match(steps[3].detail, /Policy authorized.*Rollback to v1 executed/);
  assert.match(steps[4].detail, /→ 0%/);
  const missingProof = resolved.filter(event => event.status !== 'recovered');
  assert.deepEqual(incidentWorkflow(summarize(missingProof), true).slice(3).map(step => step.status), ['complete', 'unverified']);
});

test('an escalation records abstention and a kill marks the interrupted stage', () => {
  const abstention = incidentWorkflow(summarize(escalated), true);
  assert.equal(abstention[3].status, 'skipped');
  assert.match(abstention[3].detail, /Abstained/);
  assert.equal(abstention[4].status, 'skipped');
  const interrupted = incidentWorkflow(summarize(load('killed')), true);
  assert.ok(interrupted.some(step => step.status === 'stopped'));
  assert.ok(!interrupted.some(step => step.status === 'current'));
});

test('a disconnected workflow pauses the active stage without rewriting recorded facts', () => {
  const cutoff = resolved.findIndex(event => event.type === 'hypothesis');
  const snapshot = summarize(resolved.slice(0, cutoff + 1));
  const stages = incidentWorkflow(snapshot, false);
  assert.equal(stages[0].status, 'complete');
  assert.match(stages[1].detail, /Preliminary/);
  assert.equal(stages[2].status, 'paused');
  assert.ok(!stages.some(step => step.status === 'current'));
});

test('the evidence graph joins real cited results, policy, and the measured outcome', () => {
  const graph = incidentGraph(summarize(resolved));
  assert.ok(graph.nodes.find(node => node.id === 'outcome').detail.includes('0%'));
  assert.ok(graph.links.some(link => link.to === 'hypothesis' && link.label === 'Cited evidence'));
  assert.ok(graph.links.some(link => link.from === 'policy' && link.to === 'outcome'));
  for (const link of graph.links) {
    assert.ok(graph.nodes.some(node => node.id === link.from));
    assert.ok(graph.nodes.some(node => node.id === link.to));
  }
});

test('an escalated or empty trace does not invent an authorized action or dependency', () => {
  assert.deepEqual(incidentGraph(summarize([])), {nodes: [], links: []});
  const graph = incidentGraph(summarize(escalated));
  assert.equal(graph.links.some(link => link.label === 'Action executed'), false);
  assert.ok(graph.nodes.some(node => node.id === 'outcome'));
});

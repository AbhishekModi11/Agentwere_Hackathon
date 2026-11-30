export type Fields = Record<string, unknown>;
export type Trace = {
  run_id: string; seq: number; ts: string; type: string; state?: string; tool?: string;
  status?: string; reason?: string; policy?: string; rule_id?: string; cost_usd?: number;
  flags?: string[]; args?: Fields; evidence?: Fields; result_ref?: string; approval_id?: string;
};

export const text = (value: unknown) => typeof value === 'string' ? value : '';
export const words = (value: string) => value.toLowerCase().replaceAll('_', ' ');
export const title = (value: string) => value ? value[0].toUpperCase() + words(value).slice(1) : '';
export const date = (value?: string) => value ? new Date(value).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}) : 'Unavailable';
export const duration = (value?: number) => value === undefined ? '—' : `${value.toFixed(2)}s`;
export const percent = (value?: number) => value === undefined ? '—' : `${(value * 100).toFixed(value === 0 ? 0 : 1)}%`;
export const money = (value: number) => `$${value.toFixed(6)}`;

export function summarize(run: Trace[]) {
  const start = run.find(e => e.type === 'incident_started');
  const end = run.findLast(e => e.type === 'run_ended');
  const verified = run.find(e => e.reason === 'hypothesis_verified');
  const hypotheses = run.findLast(e => e.type === 'hypothesis')?.args?.ranked;
  const ranked = Array.isArray(hypotheses) ? hypotheses as Fields[] : [];
  const action = run.find(e => e.type === 'tool_call' && e.tool === 'rollback');
  const applied = run.find(e => e.type === 'tool_result' && e.tool === 'rollback' && e.status === 'ok' && action && e.seq > action.seq && e.result_ref === action.result_ref);
  const recovery = run.find(e => e.type === 'observation' && e.status === 'recovered' && e.result_ref);
  const samples = run.flatMap(e => e.type === 'tool_result' && e.tool === 'read_metrics' && e.status === 'ok' &&
    (e.evidence?.metric === 'error_rate' || !e.evidence?.metric) && typeof e.evidence?.value === 'number'
    ? [{event: e, value: e.evidence.value, seq: e.seq}] : []);
  const before = action ? samples.findLast(sample => sample.seq < action.seq) : undefined;
  const after = recovery ? samples.find(sample => sample.event.result_ref === recovery.result_ref && sample.seq < recovery.seq && (!action || sample.seq > action.seq)) : undefined;
  const confirmed = Boolean(recovery && after);
  const elapsed = start && end ? (Date.parse(end.ts) - Date.parse(start.ts)) / 1000 : undefined;
  const injection = run.some(e => e.type === 'injection_suspected');
  const kind = text(ranked[0]?.kind);
  const category = injection ? 'Security-related inputs'
    : kind === 'config_error' ? (verified && verified.args?.version ? 'Deployment regressions' : 'Configuration errors')
    : ['dependency_error', 'dependency_failure', 'dependency_unavailable'].includes(kind) ? 'Dependency failures'
    : ['infrastructure', 'infrastructure_error', 'infrastructure_issue'].includes(kind) ? 'Infrastructure issues'
    : ['deployment_error', 'deployment_failure'].includes(kind) ? 'Deployment failures' : 'Unknown causes';
  const version = text(run.findLast(e => e.type === 'tool_result' && ['get_current_version', 'rollback'].includes(e.tool || '') && e.status === 'ok')?.evidence?.version);
  const authorization = run.some(e => e.type === 'policy_auto_approved') ? 'Policy authorized'
    : run.some(e => e.type === 'approval_granted') ? 'Human approved'
    : run.some(e => e.type === 'approval_requested') ? 'Approval required' : 'No approval recorded';

  return {
    id: start?.run_id || end?.run_id || run[0]?.run_id || '', start, end, run, ranked, verified, action, applied, recovery,
    status: end?.state || run.findLast(e => e.state)?.state || 'WAITING',
    cause: text(ranked[0]?.cause), service: text(start?.args?.service), category, version, authorization,
    target: text(action?.args?.to_version), samples, before, after, confirmed,
    elapsed: elapsed !== undefined && Number.isFinite(elapsed) && elapsed >= 0 ? elapsed : undefined,
    cost: run.reduce((sum, e) => sum + (e.cost_usd || 0), 0),
    tokens: run.reduce((sum, e) => sum + (e.type === 'llm_usage' && typeof e.args?.total_tokens === 'number' ? e.args.total_tokens : 0), 0),
  };
}

export function incidents(events: Trace[]) {
  const groups = new Map<string, Trace[]>();
  for (const event of events) {
    const run = groups.get(event.run_id) || [];
    run.push(event);
    groups.set(event.run_id, run);
  }
  return [...groups.values()].filter(run => run.some(e => e.type === 'incident_started' || e.type === 'run_ended'))
    .map(run => summarize(run.sort((a, b) => a.seq - b.seq)))
    .sort((a, b) => Date.parse(b.start?.ts || b.run[0].ts) - Date.parse(a.start?.ts || a.run[0].ts));
}

export function radarState(connected: boolean, killed: boolean | null, state: string, confirmed: boolean) {
  if (!connected) return 'DISCONNECTED';
  if (killed || state === 'KILLED') return 'KILLED';
  if (state === 'RESOLVED') return confirmed ? 'RECOVERED' : 'UNCONFIRMED';
  return state;
}

export function escalationAdvice(reason = '') {
  if (reason.includes('injection')) return 'Inspect the flagged input and verify the alert with a trusted source.';
  if (reason.includes('evidence') || reason.includes('hypothesis')) return 'Check whether logs, metrics and deployment records agree before authorizing a change.';
  if (reason.includes('approval') || reason.includes('pending')) return 'Review the approval record and verify the proposed target.';
  if (reason.includes('budget')) return 'Review usage and the configured execution limits.';
  if (reason.startsWith('llm_')) return 'Check provider availability and model configuration.';
  if (reason.includes('rollback') || reason.includes('recover')) return 'Check the deployed version and current error rate before attempting another change.';
  return 'Review the evidence and postmortem before taking action.';
}

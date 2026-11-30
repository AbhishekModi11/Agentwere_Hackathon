import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import './style.css';

type Fields = Record<string, unknown>;
type Trace = {
  run_id: string; seq: number; ts: string; type: string; state?: string; tool?: string;
  status?: string; reason?: string; policy?: string; rule_id?: string; cost_usd?: number;
  flags?: string[]; args?: Fields; evidence?: Fields; result_ref?: string;
};
type Approval = { id: string; run_id: string; tool: string; args: Fields; risk: string };
type Artifacts = { postmortem: string | null; summary: string | null };
type ControlStatus = { engaged: boolean };

async function read<T>(url: string, method = 'GET', token = ''): Promise<T> {
  const response = await fetch(url, { method, headers: token ? { 'X-Control-Token': token } : {} });
  if (!response.ok) throw new Error(`Request failed (HTTP ${response.status})`);
  return response.json() as Promise<T>;
}

const time = (value: string) => new Date(value).toLocaleTimeString();
const last = <T,>(items: T[]) => items.at(-1);
const text = (value: unknown) => typeof value === 'string' ? value : '';
const number = (value: unknown) => typeof value === 'number' ? value : 0;

function App() {
  const [events, setEvents] = useState<Trace[]>([]);
  const [connection, setConnection] = useState('Connecting');
  const [selected, setSelected] = useState('');
  const [token, setToken] = useState('');
  const [stop, setStop] = useState<boolean | null>(null);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [artifacts, setArtifacts] = useState<Artifacts | null>(null);
  const [controlError, setControlError] = useState('');
  const [artifactError, setArtifactError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const source = new EventSource('/api/events');
    source.onopen = () => setConnection('Live');
    source.onerror = () => setConnection('Disconnected · reconnecting');
    source.onmessage = (message) => {
      try {
        const event = JSON.parse(message.data) as Trace;
        setEvents(previous => previous.some(item => item.run_id === event.run_id && item.seq === event.seq)
          ? previous : [...previous.slice(-999), event]);
      } catch {
        setConnection('Trace frame could not be decoded');
      }
    };
    return () => source.close();
  }, []);

  const incidentIds = [...new Set(events.filter(event => event.type === 'incident_started' || event.type === 'run_ended').map(event => event.run_id))];
  const activeId = selected || last(incidentIds) || '';
  const run = events.filter(event => event.run_id === activeId).sort((a, b) => a.seq - b.seq);
  const currentStep = last(run.filter(event => event.state))?.state || 'WAITING';
  const terminal = last(run.filter(event => event.type === 'run_ended'));
  const status = terminal?.state || currentStep;

  useEffect(() => {
    let current = true;
    const refresh = () => {
      void read<ControlStatus>('/kill/status').then(value => { if (current) setStop(value.engaged); })
        .catch(() => { if (current) setStop(null); });
      if (token) {
        void read<Approval[]>('/approvals', 'GET', token)
          .then(items => { if (current) { setApprovals(items); setControlError(''); } })
          .catch(error => { if (current) { setApprovals([]); setControlError(error.message); } });
      }
    };
    refresh();
    const interval = window.setInterval(refresh, 1500);
    return () => { current = false; window.clearInterval(interval); };
  }, [token]);

  useEffect(() => {
    setArtifacts(null);
    setArtifactError('');
    if (!activeId || !terminal) return;
    let current = true;
    const refresh = () => {
      void read<Artifacts>(`/api/artifacts/${encodeURIComponent(activeId)}`)
        .then(value => { if (current) { setArtifacts(value); setArtifactError(''); } })
        .catch(() => { if (current) setArtifactError('Report service unavailable. Retrying.'); });
    };
    refresh();
    const interval = window.setInterval(refresh, 2000);
    return () => { current = false; window.clearInterval(interval); };
  }, [activeId, terminal]);

  async function control(path: string) {
    if (!token || busy) return;
    setBusy(true);
    setControlError('');
    try {
      await read(path, 'POST', token);
      if (path.startsWith('/kill')) setStop((await read<ControlStatus>('/kill/status')).engaged);
      else setApprovals(await read<Approval[]>('/approvals', 'GET', token));
    } catch (error) {
      setControlError(error instanceof Error ? error.message : 'Control request failed');
    } finally {
      setBusy(false);
    }
  }

  const versionEvent = last(run.filter(event => event.status === 'ok' && ['get_current_version', 'rollback'].includes(event.tool || '') && event.evidence?.version));
  const version = text(versionEvent?.evidence?.version);
  const hypotheses = last(run.filter(event => event.type === 'hypothesis'))?.args?.ranked;
  const policy = run.filter(event => event.policy || event.type.startsWith('approval_'));
  const observed = run.filter(event => event.type === 'tool_result' && event.tool === 'read_metrics' && typeof event.evidence?.value === 'number');
  const metricSamples = observed.map(event => ({ at: Date.parse(event.ts), value: number(event.evidence?.value) * 100 }));
  const deployHistory = run.find(event => event.tool === 'list_deploys' && event.type === 'tool_result')?.evidence?.deploys;
  const deployments = Array.isArray(deployHistory) ? deployHistory as Fields[] : [];
  const firstSample = metricSamples[0]?.at;
  const lastSample = last(metricSamples)?.at;
  const chartStart = firstSample === undefined ? 0 : firstSample - 1000;
  const chartEnd = lastSample === undefined ? 0 : lastSample + 1000;
  const rollback = run.find(event => event.type === 'tool_result' && event.tool === 'rollback' && event.status === 'ok');
  const cost = run.reduce((sum, event) => sum + (event.cost_usd || 0), 0);
  const tokens = run.reduce((sum, event) => sum + (event.type === 'llm_usage' ? number(event.args?.total_tokens) : 0), 0);

  return <div className="shell">
    <header className="top"><div><p className="kicker">INCIDENT RESPONSE</p><h1>First Responder</h1></div>
      <div className="connection" role="status"><span className={connection === 'Live' ? 'dot live' : 'dot'} />{connection}</div></header>
    <main className="space-y-5">
      <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" aria-label="Incident overview">
        <div className="stat"><label htmlFor="incident">Incident</label><select id="incident" value={activeId} onChange={event => setSelected(event.target.value)}>
          {incidentIds.length ? incidentIds.slice().reverse().map(id => <option key={id} value={id}>{id.slice(0, 12)}</option>) : <option value="">No incidents</option>}
        </select></div>
        <div className="stat"><span>Run status</span><strong className={`state ${status.toLowerCase()}`}>{status.replaceAll('_', ' ')}</strong></div>
        <div className="stat"><span>Last observed deployment</span><strong>{version || '—'}</strong></div>
        <div className="stat"><span>LLM usage</span><strong>{tokens.toLocaleString()} tokens</strong><small>${cost.toFixed(6)} estimated</small></div>
      </section>
      <div className="grid gap-4 lg:grid-cols-3">
        <section className="card lg:col-span-2"><div className="section-title"><h2>Error rate</h2><span>Incident trace samples</span></div>
          {metricSamples.length ? <><div className="chart"><ResponsiveContainer width="100%" height="100%">
            <LineChart data={metricSamples}><XAxis dataKey="at" type="number" domain={[chartStart, chartEnd]} tickFormatter={value => time(new Date(value as number).toISOString())} />
              <YAxis unit="%" width={48} /><Tooltip labelFormatter={value => time(new Date(Number(value)).toISOString())} />
              <Line dataKey="value" name="Error rate (%)" stroke="#53e1b9" strokeWidth={2} isAnimationActive={false} />
              {deployments.map((item) => { const at = Date.parse(text(item.timestamp)); return at >= chartStart && at <= chartEnd
                ? <ReferenceLine key={at} x={at} stroke="#f6c477" label={{ value: `Deploy ${text(item.version)}`, fill: '#f6c477' }} /> : null; })}
              {rollback && <ReferenceLine x={Date.parse(rollback.ts)} stroke="#a7baff" label={{ value: 'Rollback', fill: '#a7baff' }} />}
            </LineChart></ResponsiveContainer></div>
            <p className="muted">{deployments.map(item => text(item.version)).filter(Boolean).join(' → ') || 'Deployment history unavailable'}</p>
          </> : <p className="empty">Waiting for a successful metrics reading.</p>}</section>
        <section className="card"><div className="section-title"><h2>Operator controls</h2></div>
          <p className="muted">Kill switch {stop === null ? 'unavailable' : stop ? 'engaged' : 'ready'}</p>
          <label htmlFor="control-token">Control token</label>
          <input id="control-token" type="password" autoComplete="off" value={token} onChange={event => { setToken(event.target.value); setApprovals([]); setControlError(''); }} />
          <div className="buttons"><button className="danger" disabled={!token || busy || stop !== false}
            onClick={() => { if (window.confirm('Stop the agent and cancel active work?')) void control('/kill'); }}>Stop agent</button>
            <button disabled={!token || busy || stop !== true} onClick={() => void control('/kill/reset')}>Reset</button></div>
          {controlError && <p className="error" role="alert">{controlError}</p>}
          <h3>Approval queue</h3>
          {!token && <p className="muted">Enter the control token to view pending actions.</p>}
          {!!token && !approvals.length && <p className="muted">No pending actions.</p>}
          {approvals.map(approval => <div className="approval" key={approval.id}>
            <strong>{approval.tool}</strong><span className="muted"> {approval.risk} risk · {approval.run_id.slice(0, 8)}</span>
            <pre>{JSON.stringify(approval.args, null, 2)}</pre>
            <div className="buttons"><button disabled={busy || stop !== false} onClick={() => void control(`/approvals/${approval.id}/approve`)}>Approve</button>
              <button disabled={busy} onClick={() => void control(`/approvals/${approval.id}/deny`)}>Deny</button></div></div>)}
        </section>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="card"><h2>Execution timeline</h2>{!run.length && <p className="empty">Incident events will appear here.</p>}
          <ol className="timeline">{run.slice().reverse().map(event =>
            <li key={event.seq}><time>{time(event.ts)}</time><div><strong>{event.type.replaceAll('_', ' ')}</strong>
              <p>{[event.state, event.tool, event.status, event.reason, ...(event.flags || [])].filter(Boolean).join(' · ')}</p></div></li>)}</ol></section>
        <section className="card"><h2>Ranked hypotheses</h2>{!Array.isArray(hypotheses) || !hypotheses.length ? <p className="empty">No hypotheses recorded.</p> :
          <ol className="hypotheses">{(hypotheses as Fields[]).map((hypothesis, index) => <li key={index}>
            <strong>{text(hypothesis.cause) || text(hypothesis.kind)}</strong>
            <p>{number(hypothesis.confidence) * 100}% confidence</p>
            {Array.isArray(hypothesis.evidence_ids) && <p className="refs">Evidence {hypothesis.evidence_ids.map(String).join(', ')}</p>}</li>)}</ol>}
          <h3>Supporting evidence</h3>{!run.some(event => event.evidence) && <p className="muted">No supporting evidence recorded.</p>}
          <div className="evidence">{run.filter(event => event.evidence).map(event => <details key={event.seq}>
            <summary>{event.tool} · {event.result_ref?.slice(0, 12) || event.seq}</summary><pre>{JSON.stringify(event.evidence, null, 2)}</pre></details>)}</div>
        </section>
        <section className="card"><h2>Policy decisions</h2>{!policy.length && <p className="empty">No policy decisions recorded.</p>}
          <ul className="timeline">{policy.slice().reverse().map(event => <li key={event.seq}><time>#{event.seq}</time>
            <div>{[event.tool, event.policy || event.type, event.rule_id, event.reason].filter(Boolean).join(' · ')}</div></li>)}</ul></section>
        <section className="card"><h2>Incident report</h2>
          {artifactError && <p className="error" role="alert">{artifactError}</p>}
          <h3>Mock notification</h3>{artifacts?.summary ? <pre>{artifacts.summary}</pre> : <p className="muted">{status === 'KILLED' ? 'Notifications are skipped after kill.' : 'No notification available.'}</p>}
          <h3>Postmortem draft</h3>{artifacts?.postmortem ? <pre>{artifacts.postmortem}</pre> : <p className="muted">No postmortem available.</p>}
        </section>
      </div>
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);

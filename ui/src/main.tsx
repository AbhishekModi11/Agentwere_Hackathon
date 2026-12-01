import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Bar, BarChart, CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import './style.css';
import { CascadePanel } from './CascadePanel';

import { date, duration, escalationAdvice, incidents, incidentGraph, incidentWorkflow, money, percent, radarState, summarize, title, words, type Fields, type Trace } from './incident';

type Approval = { id: string; run_id: string; tool: string; args: Fields; risk: string };
type Artifacts = { postmortem: string | null; summary: string | null };
type ControlStatus = { engaged: boolean };

async function read<T>(url: string, method = 'GET', token = ''): Promise<T> {
  const response = await fetch(url, { method, headers: token ? { 'X-Control-Token': token } : {} });
  if (!response.ok) throw new Error(`Request failed (HTTP ${response.status})`);
  return response.json() as Promise<T>;
}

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
  const [page, setPage] = useState<Page>('Command Center');
  const [focused, setFocused] = useState('');
  const [startup, setStartup] = useState(true);
  const [replay, setReplay] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);


  useEffect(() => {
    const timeout = window.setTimeout(() => setStartup(false), 1650);

    return () => { window.clearTimeout(timeout); };
  }, []);

  useEffect(() => {
    let source: EventSource;
    let retry: number | undefined;
    function connect() {
      const stream = new EventSource('/api/events');
      source = stream;
      stream.onopen = () => setConnection('Live');
      stream.onerror = () => {
        setConnection('Disconnected · reconnecting');
        stream.close();
        retry = window.setTimeout(connect, 1000);
      };
      stream.onmessage = (message) => {
        try {
          const event = JSON.parse(message.data) as Trace;
          setConnection('Live');
          setEvents(previous => previous.some(item => item.run_id === event.run_id && item.seq === event.seq)
            ? previous : [...previous.slice(-999), event]);
        } catch {
          setConnection('Trace frame could not be decoded');
        }
      };
    }
    connect();
    return () => { source.close(); window.clearTimeout(retry); };
  }, []);

  const history = incidents(events);
  const activeId = selected || history[0]?.id || '';
  const incident = history.find(item => item.id === activeId) || summarize([]);
  const terminal = incident.end;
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



  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      setReplay(index => Math.min((index ?? 0) + 1, incident.run.length));
    }, 420);
    return () => window.clearInterval(timer);
  }, [playing, incident.run.length]);

  useEffect(() => {
    if (replay !== null && replay >= incident.run.length) setPlaying(false);
  }, [replay, incident.run.length]);

  const live = connection === 'Live';
  const current = history[0] || summarize([]);
  const state = connection === 'Connecting' ? 'CONNECTING' : radarState(live, stop, current.status, current.confirmed);
  const terminalHistory = history.filter(item => item.end);
  const confirmed = history.filter(item => item.confirmed && item.status === 'RESOLVED');
  const proof = current.confirmed || current.action ? current : confirmed[0] || current;
  const timings = confirmed.flatMap(item => item.elapsed === undefined ? [] : [item.elapsed]);
  const escalations = history.filter(item => item.status === 'ESCALATED' || item.status === 'FAILED');
  const safety = events.filter(e => SAFETY_EVENTS.has(e.type) || (e.type === 'tool_result' && e.status === 'blocked' && !events.some(other => other.run_id === e.run_id && other.type === 'policy_blocked' && other.tool === e.tool && other.seq === e.seq - 1)));
  const blocked = safety.filter(e => e.type === 'policy_blocked' || (e.type === 'tool_result' && e.status === 'blocked')).length;
  const alerts = events.filter(e => ['incident_started', 'alert_deduplicated', 'alert_rejected'].includes(e.type)).slice().reverse();
  const categories = CATEGORY_NAMES.map(name => ({ name, count: history.filter(item => item.category === name).length }));
  const seenCost = events.some(e => e.type === 'llm_usage' && typeof e.cost_usd === 'number');
  const totalCost = history.reduce((sum, item) => sum + item.cost, 0);
  const repeated = Object.entries(history.reduce<Record<string, number>>((counts, item) => {
    if (item.verified && item.cause) {
      const key = JSON.stringify([item.service || 'Unknown service', item.category, item.cause]);
      counts[key] = (counts[key] || 0) + 1;
    }
    return counts;
  }, {})).filter(([, count]) => count > 1).sort((a, b) => b[1] - a[1]);
  const report = (
    <Card title="Incident report">
      {artifactError && <p className="error" role="alert">{artifactError}</p>}
      <details><summary>Postmortem</summary>{artifacts?.postmortem ? <pre>{artifacts.postmortem}</pre> : <p className="muted">No postmortem available.</p>}</details>
      <details><summary>Mock notification</summary>{artifacts?.summary ? <pre>{artifacts.summary}</pre> : <p className="muted">{incident.status === 'KILLED' ? 'Notification skipped after kill.' : 'No notification available.'}</p>}</details>
    </Card>
  );
  const switchPage = (targetPage: Page) => {
    setPage(targetPage);
    setPlaying(false);
    setReplay(null);
  };
  const inspect = (id: string) => {
    setSelected(id);
    switchPage('Incident History');
  };
  const controls = (includeQueue: boolean) => (
    <Card title={includeQueue ? 'Pending approvals' : 'Emergency stop'} detail={!includeQueue ? stop === null ? 'Unknown' : stop ? 'Engaged' : 'Ready' : undefined}>
      <label htmlFor="control-token">Local control token</label>
      <input id="control-token" type="password" autoComplete="off" value={token} onChange={event => {
        setToken(event.target.value); setApprovals([]); setControlError('');
      }} />
      {!includeQueue && <div className="actions">
        <button className="danger" disabled={!token || busy || stop !== false} onClick={() => {
          if (window.confirm('Stop the agent and cancel active work?')) void control('/kill');
        }}>Stop agent</button>
        <button disabled={!token || busy || stop !== true} onClick={() => void control('/kill/reset')}>Reset</button>
      </div>}
      {controlError && <p className="error" role="alert">{controlError}</p>}
      {includeQueue && (!token ? <p className="muted">Enter the control token to view pending actions.</p>
        : !approvals.length ? <p className="muted">{controlError ? 'Approval queue unavailable.' : 'No pending actions.'}</p>
        : approvals.map(approval => <div className="queue-item" key={approval.id}>
          <strong>{title(approval.tool)}</strong> <span className="muted">{approval.risk} risk · {approval.run_id.slice(0, 8)}</span>
          <details><summary>Validated arguments</summary><pre>{JSON.stringify(approval.args, null, 2)}</pre></details>
          <div className="actions">
            <button disabled={busy || stop !== false} onClick={() => void control(`/approvals/${approval.id}/approve`)}>Approve</button>
            <button disabled={busy} onClick={() => void control(`/approvals/${approval.id}/deny`)}>Deny</button>
          </div>
        </div>))}
    </Card>
  );
  const stats = (
    <div className="stats" aria-label="Recorded incident totals">
      <Stat label="Recorded" value={history.length} />
      <Stat label="Resolved" value={history.filter(item => item.status === 'RESOLVED').length} tone="teal" />
      <Stat label="Escalated" value={history.filter(item => item.status === 'ESCALATED').length} tone="amber" />
      <Stat label="Failed" value={history.filter(item => item.status === 'FAILED').length} tone="red" />
      <Stat label="Killed" value={history.filter(item => item.status === 'KILLED').length} tone="red" />
    </div>
  );

  return <div className="app-shell workspace-shell">
    {startup && <div className="startup"><Radar state="WAITING" opening /><strong>First Responder</strong><span>Detect. Investigate. Recover. Verify.</span><button onClick={() => setStartup(false)}>Skip</button></div>}
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Radar state="DISCONNECTED" /></div><div>First Responder<span>Incident operations</span></div></div>
      <nav aria-label="Dashboard sections">{PAGES.map(([name, icon]) => <button type="button" key={name} title={name} aria-label={name} aria-current={name === page ? 'page' : undefined} onClick={() => switchPage(name)}>
        <Icon name={icon} /><span>{name}</span>
      </button>)}</nav>
      <div className="sidebar-status"><span className={`signal ${live ? 'online' : ''}`} />{live ? 'Trace stream connected' : connection}</div>
    </aside>
    <main className="workspace">
      <header className="page-header"><div className="workspace-title"><span>First Responder</span><h1>{page}</h1></div><div className="connection" role="status"><span className={`signal ${live ? 'online' : ''}`} />{connection}</div></header>
      {page === 'Command Center' && new URLSearchParams(window.location.search).get('scenario') === 'cascade' && <CascadePanel token={token} />}
      {page === 'Command Center' && <IncidentWorkspace
        current={current} focused={history.find(item => item.id === focused) || current}
        proof={proof} history={history} state={state} live={live} stopped={stop === true}
        alerts={alerts} safety={safety} controls={controls(false)}
        onFocus={setFocused} onInspect={inspect} onEscalations={() => switchPage('Escalations')}
      />}
      {page === 'Alert Center' && <Card title="Alert history" detail={`${alerts.length} recorded`}>
        <EventList events={alerts} onInspect={id => { if (history.some(item => item.id === id)) inspect(id); }} empty="No alerts recorded in this trace window." />
      </Card>}
      {page === 'Incident History' && <div className="history-grid">
        <Card title="Recorded incidents">
          {!history.length && <p className="empty">No incidents are available in the trace stream.</p>}
          <ul className="incident-list">{history.map(item => <li key={item.id}><button className={item.id === activeId ? 'selected-row' : ''} onClick={() => { setSelected(item.id); setReplay(null); setPlaying(false); }}>
            <span><strong>{item.category}</strong><small>{item.service || item.id.slice(0, 8)} · {date(item.start?.ts)}</small></span><span><span className={`status status-${item.status.toLowerCase()}`}>{title(item.status)}</span><small>{duration(item.elapsed)}</small></span>
          </button></li>)}</ul>
        </Card>
        <div className="stack">
          <Card title="Incident detail" detail={incident.id.slice(0, 8)}>
            {incident.id ? <><div className="summary-meta"><span>{title(incident.status)}</span><span>{incident.service || 'Unknown service'}</span><span>{duration(incident.elapsed)}</span></div>
              <p>{actionLabel(incident)} · {outcomeLabel(incident)}</p>
            </> : <p className="empty">Select an incident to inspect its evidence.</p>}
          </Card>
          {incident.id && <><Recovery item={incident} /><EvidenceMap item={incident} />
            <Card title={replay === null ? 'Recorded timeline' : 'Historical replay'} detail={replay === null ? 'Recorded trace' : `${replay} of ${incident.run.length} events`}>
              {replay === null ? <button onClick={() => { setReplay(0); setPlaying(true); }}>Start replay</button> : <div className="actions replay-controls">
                <button onClick={() => { if (replay >= incident.run.length) setReplay(0); setPlaying(!playing); }}>{playing ? 'Pause' : 'Play'}</button>
                <button onClick={() => { setPlaying(false); setReplay(null); }}>Exit replay</button>
                <label className="range-label">Replay position <input type="range" min="0" max={incident.run.length} value={replay} onChange={event => { setPlaying(false); setReplay(Number(event.target.value)); }} /></label>
              </div>}
              <EventList events={incident.run.slice(0, replay ?? incident.run.length).slice().reverse()} empty="No events at this position." />
            </Card>
            {report}
          </>}
        </div>
      </div>}
      {page === 'Incident Categories' && <div className="split-grid">
        <Card title="Incident category distribution" detail="Recorded trace">
          {!history.length ? <p className="empty">No recorded incidents to categorize.</p> : <ul className="distribution">{categories.map(item => <li key={item.name}>
            <div><span>{item.name}</span><strong>{item.count}</strong></div><span className="track"><span style={{ width: `${item.count / history.length * 100}%` }} /></span>
          </li>)}</ul>}
        </Card>
        <Card title="Repeated causes" detail="Verified hypotheses">
          {repeated.length ? <ul className="pattern-list">{repeated.map(([key, count]) => {
            const [service, category, cause] = JSON.parse(key) as string[];
            return <li key={key}><strong>{count} × {category}</strong><span>{service} · {cause}</span></li>;
          })}</ul> : <p className="empty">No repeated verified causes in the available history.</p>}
        </Card>
      </div>}
      {page === 'Escalations' && <div className="split-grid">
        <Card title="Completed escalations" detail={`${escalations.length} recorded`}>
          {escalations.length ? <ul className="pattern-list">{escalations.map(item => <li key={item.id}>
            <button className="quiet" onClick={() => inspect(item.id)}>{title(item.end?.reason || item.status)} →</button>
            <span>{item.service || item.id.slice(0, 8)} · {date(item.end?.ts)}</span><p>{escalationAdvice(item.end?.reason)}</p>
          </li>)}</ul> : <p className="empty">No escalations or failures recorded.</p>}
        </Card>
        {controls(true)}
      </div>}
      {page === 'Safety Center' && <>
        <div className="stats safety-stats"><Stat label="Blocked operations" value={blocked} tone="red" /><Stat label="Injection findings" value={safety.filter(e => e.type === 'injection_suspected').length} tone="amber" /><Stat label="Budget limits reached" value={safety.filter(e => e.type === 'budget_exceeded').length} tone="amber" /><Stat label="Emergency stop" value={stop === null ? 'Unknown' : stop ? 'Engaged' : 'Ready'} /></div>
        <div className="split-grid"><Card title="Safety event log"><EventList events={safety.slice().reverse()} empty="No safety events recorded." /></Card>{controls(false)}</div>
      </>}
      {page === 'Reports & Analytics' && <>
        {stats}
        <div className="stats safety-stats">
          <Stat label="Average verified recovery" value={duration(timings.length ? timings.reduce((sum, value) => sum + value, 0) / timings.length : undefined)} />
          <Stat label="Verified recovery rate" value={percent(terminalHistory.length ? confirmed.length / terminalHistory.length : undefined)} tone="teal" />
          <Stat label="Recorded estimated cost" value={seenCost ? money(totalCost) : 'Unavailable'} />
          <Stat label="Blocked operations" value={blocked} tone="red" />
        </div>
        <div className="split-grid"><Card title="Reports by incident">
          {history.length ? <ul className="pattern-list">{history.map(item => <li key={item.id}><button className="quiet" onClick={() => { setSelected(item.id); }}>{item.id.slice(0, 8)} · {title(item.status)}</button><span>{item.tokens ? `${item.tokens} tokens · ${money(item.cost)} estimated` : 'Usage unavailable'}</span></li>)}</ul> : <p className="empty">No incident reports recorded.</p>}
        </Card>{report}</div>
      </>}
      <footer>Statistics reflect the trace events currently available to this dashboard.</footer>
    </main>
  </div>;
}

type Incident = ReturnType<typeof summarize>;
type Page = typeof PAGES[number][0];
const PAGES = [
  ['Command Center', 'grid'], ['Alert Center', 'alert'], ['Incident History', 'history'],
  ['Incident Categories', 'layers'], ['Escalations', 'arrow'], ['Safety Center', 'shield'], ['Reports & Analytics', 'chart'],
] as const;
const CATEGORY_NAMES = ['Deployment regressions', 'Configuration errors', 'Dependency failures', 'Deployment failures', 'Infrastructure issues', 'Security-related inputs', 'Unknown causes'];
const RADAR_LABELS: Record<string, string> = { CONNECTING: 'Connecting to trace stream', WAITING: 'Waiting for alerts', STARTED: 'Incident detected', INVESTIGATING: 'Investigating', VERIFYING: 'Verifying evidence', PROPOSING: 'Evaluating action', AWAITING_APPROVAL: 'Awaiting approval', ACTING: 'Remediating', CONFIRMING: 'Measuring recovery', RECOVERED: 'Recovery verified', UNCONFIRMED: 'Recovery evidence unavailable', ESCALATED: 'Escalated', FAILED: 'Failed', KILLED: 'Stopped', DISCONNECTED: 'Connection lost' };
const SAFETY_EVENTS = new Set(['policy_blocked', 'policy_auto_approved', 'injection_suspected', 'budget_exceeded', 'approval_requested', 'approval_granted', 'approval_denied', 'approval_expired', 'killed', 'summary_skipped']);

function Icon({name}: {name: string}) {
  const paths: Record<string, string> = {
    grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    alert: 'M12 3 2 20h20L12 3zM12 9v4m0 3v1',
    history: 'M3 12a9 9 0 1 1 2 6M3 5v7h7m2-5v5l3 2',
    layers: 'm12 3 9 5-9 5-9-5 9-5zm-9 9 9 5 9-5m-18 4 9 5 9-5',
    arrow: 'M5 19 19 5M10 5h9v9',
    shield: 'm12 3 8 3v6c0 5-3 7-8 9-5-2-8-4-8-9V6l8-3zm-4 9 3 3 5-6',
    chart: 'M4 3v17h17M8 15l4-5 4 2 5-6',
  };
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}

function Radar({state, opening = false, instrument = false}: {state: string; opening?: boolean; instrument?: boolean}) {
  return <svg aria-hidden="true" className={`radar radar-${state.toLowerCase()}${opening ? ' radar-opening' : ''}`} viewBox="0 0 200 200">
    <circle className="radar-floor" cx="100" cy="100" r="83" />
    {[22, 43, 64, 83].map(r => <circle className="radar-ring" cx="100" cy="100" r={r} key={r} />)}
    <path className="radar-axis" d="M17 100h166M100 17v166" />
    {instrument && <g className="radar-graticule">
      {[0, 30, 60, 90, 120, 150].map(angle => <path key={angle} d="M17 100h166" transform={`rotate(${angle} 100 100)`} />)}
      <circle cx="100" cy="100" r="89" /><circle cx="100" cy="100" r="73" />
    </g>}
    <g className="radar-sweep"><path d="M100 100 100 17A83 83 0 0 1 147 32Z" /><path className="radar-beam" d="M100 100V18" /></g>
    <circle className="radar-pulse" cx="100" cy="100" r="42" />
    {!instrument && <><circle className="radar-node" cx="129" cy="69" r="3" /><circle className="radar-node node-two" cx="70" cy="121" r="3" /><circle className="radar-node node-three" cx="147" cy="126" r="2.5" /></>}
    <circle className="radar-core" cx="100" cy="100" r="5" />
    {state === 'RECOVERED' && <path className="radar-check" d="m83 100 11 11 22-25" />}
    {state === 'KILLED' && <path className="radar-check" d="M94 85v30m12-30v30" />}
  </svg>;
}

function Card({title: name, detail, action, className = '', children}: {title: string; detail?: string; action?: React.ReactNode; className?: string; children: React.ReactNode}) {
  return <section className={`card ${className}`}><div className="card-head"><h2>{name}</h2>{action || (detail && <span>{detail}</span>)}</div>{children}</section>;
}

function Stat({label, value, tone = ''}: {label: string; value: string | number; tone?: string}) {
  return <div className={`stat ${tone}`}><span>{label}</span><strong>{value}</strong></div>;
}

function actionLabel(item: Incident) {
  if (item.applied) return `Rolled back to ${item.target || item.version || 'the recorded target'}`;
  if (item.action) return `Rollback attempted${item.target ? ` to ${item.target}` : ''}`;
  return item.status === 'ESCALATED' ? 'Abstained from remediation' : 'No rollback recorded';
}

function outcomeLabel(item: Incident) {
  if (item.confirmed) return 'Measured recovery verified';
  if (item.status === 'RESOLVED') return 'Recorded as resolved · measurement unavailable';
  if (item.end?.reason) return title(item.end.reason);
  if (item.applied) return 'Rollback executed · recovery unverified';
  return item.id ? title(item.status) : 'Unavailable';
}

function IncidentJourney({item, connected, stopped}: {item: Incident; connected: boolean; stopped: boolean}) {
  const steps = incidentWorkflow(item, connected, stopped);
  const labels = {
    complete: 'Complete', current: 'Current', pending: 'Pending', paused: 'Connection unavailable',
    stopped: 'Stopped', skipped: 'Not reached', unverified: 'Unverified',
  };
  const icons = ['alert', 'layers', 'history', 'shield', 'chart'];
  return <Card title="Incident workflow" className="journey-card">
    <ol className="incident-journey">
      {steps.map((step, index) => <li key={step.label} className={`journey-${step.status}`} aria-current={step.status === 'current' ? 'step' : undefined}>
        <div className="journey-heading"><span className="journey-icon"><Icon name={icons[index]} /></span><strong>{step.label}</strong></div>
        <span className="journey-state">{labels[step.status]}</span>
        <p>{step.detail}</p>
      </li>)}
    </ol>
  </Card>;
}

function Recovery({item, historical = false}: {item: Incident; historical?: boolean}) {
  const proof = [
    ...(item.before ? [{label: 'Before', value: item.before.value * 100}] : []),
    ...(item.after ? [{label: 'After', value: item.after.value * 100}] : []),
  ];
  return <Card title="Recovery proof" detail={historical ? `Previous incident · ${item.id.slice(0, 8)}` : item.confirmed ? 'Verified measurement' : 'Unverified'}>
    <div className="proof-numbers">
      <div><span>Before remediation</span><strong>{percent(item.before?.value)}</strong></div>
      <div><span>After remediation</span><strong className={item.confirmed ? 'teal' : undefined}>{percent(item.after?.value)}</strong></div>
    </div>
    {proof.length ? <div className="proof-chart" aria-label="Recorded before and after error rate">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={proof} margin={{left: -14, right: 12, top: 6}}>
          <CartesianGrid vertical={false} stroke="#26374b" /><XAxis dataKey="label" tick={{fill: '#9baec2', fontSize: 12}} />
          <YAxis unit="%" tick={{fill: '#9baec2', fontSize: 11}} /><Tooltip formatter={(value: number) => `${value.toFixed(1)}%`} contentStyle={{background: '#14243a', borderColor: '#36516f'}} />
          <Bar name="Error rate" dataKey="value" fill="#38cfaa" barSize={46} radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div> : <p className="empty">No comparable remediation samples are available.</p>}
    {item.samples.length > 0 && <details><summary>Recorded service trend</summary><div className="trend-chart">
      <ResponsiveContainer width="100%" height="100%"><LineChart data={item.samples.map(sample => ({seq: sample.seq, rate: sample.value * 100}))}>
        <CartesianGrid vertical={false} stroke="#26374b" /><XAxis dataKey="seq" type="number" domain={['dataMin', 'dataMax']} tick={{fill: '#9baec2'}} /><YAxis unit="%" tick={{fill: '#9baec2'}} />
        <Tooltip formatter={(value: number) => `${value.toFixed(1)}%`} contentStyle={{background: '#14243a', borderColor: '#36516f'}} />
        {item.action && <ReferenceLine x={item.action.seq} stroke="#efb96c" label={{value: 'Rollback', fill: '#efb96c'}} />}
        <Line dataKey="rate" name="Error rate" stroke="#38cfaa" strokeWidth={2} isAnimationActive={false} />
      </LineChart></ResponsiveContainer>
    </div></details>}
  </Card>;
}

function EvidenceMap({item}: {item: Incident}) {
  const refs = item.verified?.args?.evidence_ids;
  const map = [
    ['Detection', item.start ? date(item.start.ts) : 'Waiting for alert', !!item.start],
    ['Evidence', Array.isArray(refs) ? `${refs.length} verified references` : 'Verification evidence unavailable', Array.isArray(refs) && refs.length > 0],
    ['Hypothesis', item.verified ? 'Verified' : 'Unverified', !!item.verified],
    ['Policy', item.authorization, item.authorization !== 'No approval recorded'],
    ['Remediation', actionLabel(item), !!item.applied],
    ['Outcome', outcomeLabel(item), item.confirmed],
  ] as const;
  const evidence = item.run.filter(event => event.evidence);
  return <Card title="Evidence-to-action map">
    <ol className="evidence-map">{map.map(([label, detail, done]) => <li key={label}><span className={`stage-dot ${done ? 'complete' : ''}`}></span><div><strong>{label}</strong><span>{detail}</span></div></li>)}</ol>
    {(item.ranked.length > 0 || evidence.length > 0) && <details><summary>Hypotheses and supporting evidence</summary>
      {item.ranked.map((hypothesis: Fields, index) => <div className="hypothesis" key={index}><strong>{String(hypothesis.cause || hypothesis.kind || 'Unknown cause')}</strong>
        {Array.isArray(hypothesis.evidence_ids) && <small>{hypothesis.evidence_ids.map(String).join(' · ')}</small>}</div>)}
      {evidence.map(event => <details key={event.seq}><summary>{title(event.tool || event.type)} · {event.result_ref?.slice(0, 12) || event.seq}</summary><pre>{JSON.stringify(event.evidence, null, 2)}</pre></details>)}
    </details>}
  </Card>;
}

function EventList({events, empty, onInspect}: {events: Trace[]; empty: string; onInspect?: (id: string) => void}) {
  return events.length ? <ol className="timeline">{events.map(event => <li key={`${event.run_id}:${event.seq}`}>
    <time dateTime={event.ts}>{new Date(event.ts).toLocaleTimeString()}</time>
    <div>{onInspect && event.type !== 'alert_rejected' ? <button className="quiet" onClick={() => onInspect(event.run_id)}>{title(event.type)}</button> : <strong>{title(event.type)}</strong>}
      <p>{[event.tool, event.state, event.status, event.reason || (typeof event.args?.reason === 'string' ? event.args.reason : ''), event.rule_id].filter(Boolean).map(value => words(value!)).join(' · ')}</p>
    </div>
  </li>)}</ol> : <p className="empty">{empty}</p>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);


type WorkspaceProps = {
  current: Incident; focused: Incident; proof: Incident; history: Incident[];
  state: string; live: boolean; stopped: boolean; alerts: Trace[]; safety: Trace[];
  controls: React.ReactNode; onFocus: (id: string) => void; onInspect: (id: string) => void;
  onEscalations: () => void;
};

function IncidentWorkspace(props: WorkspaceProps) {
  const {current, focused, proof, history, state, live, stopped, alerts, safety, controls, onFocus, onInspect, onEscalations} = props;
  const [view, setView] = useState<'radar' | 'graph'>('radar');
  const outcomes = [
    ['Resolved', 'RESOLVED', 'teal'], ['Escalated', 'ESCALATED', 'amber'],
    ['Killed', 'KILLED', 'red'], ['Failed', 'FAILED', 'red'],
  ];
  const activeCount = history.filter(item => !item.end).length;
  const recovery = focused.action || focused.confirmed ? focused : proof;
  return <div className="operations">
    <header className="operation-context">
      <div><span className="context-label">Incident operations</span><h2>{focused.service || 'Service awaiting evidence'}</h2>
        <span className="context-meta">{focused.id ? `${focused.id.slice(0, 12)} · ${date(focused.start?.ts)}` : 'No incident received in this trace window'}</span></div>
      <div className="context-facts"><span className={`status status-${focused.status.toLowerCase()}`}>{title(focused.status)}</span>
        <span>{focused.version ? `Observed ${focused.version}` : 'Version unavailable'}</span><span>{duration(focused.elapsed)}</span></div>
    </header>
    <IncidentJourney item={focused} connected={live} stopped={stopped} />
    <div className="operation-grid">
      <aside className="operation-rail">
        <Card title="Alert activity" detail={`${alerts.length} in trace`}>
          <div className="activity-total"><strong>{activeCount}</strong><span>Active incidents</span></div>
          <dl className="outcome-rows">{outcomes.map(([label, outcome, tone]) => <div key={outcome}><dt><span className={`outcome-dot ${tone}`} />{label}</dt><dd>{history.filter(item => item.status === outcome).length}</dd></div>)}</dl>
          <div className="compact-events"><EventList events={alerts.slice(0, 4)} empty="No alert events recorded." /></div>
        </Card>
        <Card title="Recent incidents">
          {history.length ? <ul className="rail-incidents">{history.slice(0, 6).map(item => <li key={item.id}>
            <button aria-pressed={focused.id === item.id} onClick={() => onFocus(item.id)}>
              <strong>{item.category}</strong><small>{item.id.slice(0, 8)} · {title(item.status)}</small>
            </button>
          </li>)}</ul> : <p className="muted">No recorded incidents.</p>}
          {focused.id !== current.id && <button className="quiet" onClick={() => onFocus('')}>Follow latest incident</button>}
        </Card>
      </aside>
      <section className="operation-center" aria-label="Incident visualization">
        <div className="visual-tabs" role="group" aria-label="Visualization">
          <button aria-pressed={view === 'radar'} onClick={() => setView('radar')}><Icon name="grid" /> Response radar</button>
          <button aria-pressed={view === 'graph'} onClick={() => setView('graph')}><Icon name="layers" /> Evidence graph</button>
        </div>
        {view === 'radar' ? <div className="radar-field">
          <div className="radar-field-top"><span>Trace activity</span><span className={`status status-${state.toLowerCase()}`}>{RADAR_LABELS[state] || title(state)}</span></div>
          <div className="radar-instrument">
            <Radar state={state} instrument />
            {history.slice(0, 8).map((item, index) => {
              const angle = (index * 137.508 - 76) * Math.PI / 180;
              const radius = index % 2 ? 28 : 34;
              const label = `${item.category} · ${title(item.status)} · ${item.id.slice(0, 8)}`;
              return <button key={item.id} className={`radar-contact status-${item.status.toLowerCase()}`} title={label} aria-label={label}
                aria-pressed={focused.id === item.id} style={{left: `${50 + radius * Math.cos(angle)}%`, top: `${50 + radius * Math.sin(angle)}%`}}
                onClick={() => onFocus(item.id)} />;
            })}
          </div>
          <div className="radar-legend"><span className="teal">● Resolved</span><span className="amber">● Escalated</span><span className="red">● Killed / failed</span><span>● Active / other</span></div>
        </div> : <EvidenceGraph key={focused.id} item={focused} />}
      </section>
      <aside className="operation-inspector" aria-label="Incident inspector">
        <Card title="Incident inspector" detail={focused.id.slice(0, 8)}>
          <dl className="inspector-details">
            <div><dt>Cause</dt><dd>{focused.cause ? `${focused.verified ? 'Verified' : 'Preliminary'} · ${focused.cause}` : 'No hypothesis recorded'}</dd></div>
            <div><dt>Action</dt><dd>{actionLabel(focused)}</dd></div>
            <div><dt>Outcome</dt><dd>{outcomeLabel(focused)}</dd></div>
            <div><dt>Policy</dt><dd>{focused.authorization}</dd></div>
          </dl>
          <div className="actions">
            {focused.id && <button className="quiet" onClick={() => onInspect(focused.id)}>Open incident →</button>}
            <button className="quiet" onClick={onEscalations}>Approval queue →</button>
          </div>
        </Card>
        {controls}
      </aside>
    </div>
    <div className="operation-bottom">
      <Recovery item={recovery} historical={recovery.id !== focused.id} />
      <Card title="Investigation activity" detail={focused.id.slice(0, 8)}>
        <EventList events={focused.run.filter(event => event.type !== 'tool_call').slice(-8).reverse()} empty="No incident events recorded." />
      </Card>
      <Card title="Safety activity"><EventList events={safety.slice(-6).reverse()} empty="No safety events recorded." /></Card>
    </div>
  </div>;
}

const GRAPH_POSITIONS: Record<string, [number, number]> = {
  service: [11, 48], metrics: [34, 16], logs: [34, 37], deployments: [34, 60], diff: [34, 82],
  hypothesis: [57, 28], policy: [76, 48], outcome: [89, 75],
};

function EvidenceGraph({item}: {item: Incident}) {
  const {nodes, links} = incidentGraph(item);
  const [selected, setSelected] = useState('service');
  const node = nodes.find(entry => entry.id === selected);
  if (!nodes.length) return <p className="empty graph-empty">No incident evidence available.</p>;
  return <div className="evidence-graph">
    <div className="graph-scroll"><div className="graph-canvas" aria-label="Recorded incident relationships">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {links.map(link => {
          const [x1, y1] = GRAPH_POSITIONS[link.from];
          const [x2, y2] = GRAPH_POSITIONS[link.to];
          const middle = (x1 + x2) / 2;
          return <path key={`${link.from}-${link.to}`} className={selected === link.from || selected === link.to ? 'edge-selected' : ''}
            d={`M ${x1} ${y1} C ${middle} ${y1}, ${middle} ${y2}, ${x2} ${y2}`} vectorEffect="non-scaling-stroke" />;
        })}
      </svg>
      {nodes.map(entry => {
        const [x, y] = GRAPH_POSITIONS[entry.id];
        return <button key={entry.id} className={`graph-node graph-${entry.id}`} aria-pressed={selected === entry.id}
          style={{left: `${x}%`, top: `${y}%`}} onClick={() => setSelected(entry.id)}>
          <span className="graph-node-mark" /><span>{entry.label}</span>
        </button>;
      })}
    </div></div>
    {node && <section className="graph-description" aria-live="polite">
      <h3>{node.label}</h3><p>{node.detail}</p>
      {links.some(link => link.from === selected || link.to === selected) && <ul>
        {links.filter(link => link.from === selected || link.to === selected).map(link => <li key={`${link.from}-${link.to}`}>
          {link.label} · {nodes.find(entry => entry.id === (link.from === selected ? link.to : link.from))?.label}
        </li>)}
      </ul>}
      {node.event && <details><summary>Recorded event #{node.event.seq}</summary><pre>{JSON.stringify(node.event.evidence || node.event.args || node.event, null, 2)}</pre></details>}
    </section>}
  </div>;
}

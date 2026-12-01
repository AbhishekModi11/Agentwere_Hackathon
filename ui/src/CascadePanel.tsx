import { useEffect, useState } from 'react';

type Snapshot = {
  phase: string; feature_count: number; duplicate_count: number; limit: number;
  guardian: boolean; distribution_paused: boolean; generator_isolated: boolean;
  quarantined: string[]; metrics: Record<string, number[]>;
  dependencies: Record<string, string[]>; events: {phase: string; ts: number}[];
};
type Command = 'inject' | 'inject-fault' | 'inject-failed-canary' | 'reset';

const controls: [Command, string][] = [
  ['inject', 'Test guardian'], ['inject-fault', 'Inject cascade'],
  ['inject-failed-canary', 'Inject failed canary'], ['reset', 'Reset sandbox'],
];

export function CascadePanel({token}: {token: string}) {
  const [status, setStatus] = useState<Snapshot>();
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState('application');
  useEffect(() => {
    const controller = new AbortController();
    async function refresh() {
      try {
        const response = await fetch('/api/cascade/status', {signal: controller.signal});
        if (!response.ok) throw new Error('Sandbox unavailable');
        setStatus(await response.json() as Snapshot);
        setOffline(false);
      } catch {
        if (!controller.signal.aborted) setOffline(true);
      }
    }
    void refresh();
    const timer = window.setInterval(refresh, 1000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  async function command(operation: Command) {
    if (operation !== 'reset' && !window.confirm('Run this fault scenario in the isolated sandbox?')) return;
    setBusy(true);
    setError('');
    try {
      const response = await fetch(`/api/cascade/${operation}`, {method: 'POST', headers: {'X-Control-Token': token}});
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      setStatus(body as Snapshot);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Scenario request failed');
    } finally {
      setBusy(false);
    }
  }

  const affected = Object.values(status?.metrics || {}).filter(codes => (codes.at(-1) ?? 0) >= 500).length;
  const samples = status?.metrics[selected] || [];
  const powers = samples.map(value => Number(value >= 500));
  const path = powers.map((value, index) => `${index * (300 / Math.max(powers.length - 1, 1))},${70 - value * 55}`).join(' ');
  const start = status?.events[0]?.ts;
  return <section className="card cascade-panel" aria-label="Configuration cascade sandbox">
    <div className="card-head"><h2>Configuration cascade sandbox</h2><span>{offline ? 'Connection lost · last recorded state' : status ? status.phase.replaceAll('_', ' ') : 'Connecting'}</span></div>
    {status && <><div className="stats safety-stats">
      <div className="stat"><span>Candidate features</span><strong>{status.feature_count || '—'} / {status.limit}</strong></div>
      <div className="stat"><span>Affected services</span><strong>{affected}</strong></div>
      <div className="stat"><span>Distribution</span><strong>{status.distribution_paused ? 'Paused' : 'Enabled'}</strong></div>
      <div className="stat"><span>Guardian</span><strong>{status.guardian ? 'Enforced' : 'Test bypass'}</strong></div>
    </div>
    <div className="cascade-workspace">
      <div><h3>Service dependencies</h3><div className="cascade-topology">
        {Object.entries(status.dependencies).map(([name, dependencies]) => <div key={name}>
          <button type="button" aria-pressed={selected === name} onClick={() => setSelected(name)}>{name} · {status.metrics[name]?.at(-1) || '—'}</button>
          <span aria-hidden="true">→</span>
          {dependencies.map(dependency => <button type="button" key={dependency} aria-pressed={selected === dependency}
            onClick={() => setSelected(dependency)}>{dependency} · {status.metrics[dependency]?.at(-1) || '—'}</button>)}
        </div>)}
      </div><p className="muted">Quarantined versions: {status.quarantined.length} · Generator {status.generator_isolated ? 'isolated' : 'available'}</p></div>
      <div><h3>{selected} HTTP failures</h3>
        {powers.length ? <><svg viewBox="0 0 300 80" role="img" aria-label="HTTP 5xx samples, 0 or 100 percent">
          <line x1="0" x2="300" y1="70" y2="70" stroke="currentColor" opacity=".25" />
          <polyline points={path} fill="none" stroke="var(--teal)" strokeWidth="2" />
          {powers.map((value, index) => <circle key={index} cx={index * (300 / Math.max(powers.length - 1, 1))} cy={70 - value * 55} r="3" fill={value ? 'var(--red)' : 'var(--teal)'} />)}
        </svg><p className="muted">{powers.filter(Boolean).length} of {powers.length} recent probes returned 5xx.</p></> : <p className="muted">Waiting for HTTP probes.</p>}
      </div>
    </div>
    {status.events.length > 0 && <ol className="cascade-stages">{status.events.map((event, index) =>
      <li key={index}>{event.phase} <span>{start === undefined ? '' : `+${(event.ts - start).toFixed(1)}s`}</span></li>)}</ol>}
    </>}
    <div className="actions">{controls.map(([operation, label]) => <button key={operation} disabled={!token || busy || offline || !status}
      onClick={() => void command(operation)}>{label}</button>)}</div>
    {!token && <p className="muted">Enter the local operator token in Emergency stop to run a sandbox test.</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}

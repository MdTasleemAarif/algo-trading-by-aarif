'use client';

import { FormEvent, useEffect, useMemo, useState } from 'react';

type Row = Record<string, unknown>;
type Api = (path: string, body?: unknown) => Promise<any>;

const text = (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);

function Records({ rows, fields }: { rows: Row[]; fields: string[] }) {
  if (!rows.length) return <p className="muted">No records yet.</p>;
  return <div className="tablewrap"><table><thead><tr>{fields.map(field => <th key={field}>{field.replaceAll('_', ' ')}</th>)}</tr></thead><tbody>{rows.map((row, index) => <tr key={text(row.id ?? index)}>{fields.map(field => <td key={field} title={text(row[field])}>{text(row[field]).slice(0, 120)}</td>)}</tr>)}</tbody></table></div>;
}

export default function Advanced({ api, instruments }: { api: Api; instruments: Row[] }) {
  const [status, setStatus] = useState<Row>({});
  const [venue, setVenue] = useState('UPSTOX');
  const [instrument, setInstrument] = useState('PAPER_EQ');
  const [timeframe, setTimeframe] = useState('15m');
  const [password, setPassword] = useState('');
  const [otp, setOtp] = useState('');
  const [referenceJson, setReferenceJson] = useState('{\n  "actions": [],\n  "fx_quotes": [],\n  "asset_lots": [],\n  "charges": [],\n  "tax_rules": [],\n  "cash_statements": []\n}');
  const [replayJson, setReplayJson] = useState('{\n  "events": []\n}');
  const [streamsEnabled, setStreamsEnabled] = useState(false);
  const [streamsRequired, setStreamsRequired] = useState(true);
  const [taxStart, setTaxStart] = useState(`${new Date().getUTCFullYear()}-04-01T00:00:00+00:00`);
  const [taxEnd, setTaxEnd] = useState(new Date().toISOString());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<Row | null>(null);

  const available = useMemo(() => instruments.filter(item => item.venue === venue), [instruments, venue]);
  const rows = (key: string) => (status[key] as Row[] | undefined) ?? [];

  async function refresh() {
    const next = await api('/advanced/status');
    setStatus(next);
    const stream = (next.stream_configuration ?? {}) as Row;
    setStreamsEnabled(Boolean(stream.enabled));
    setStreamsRequired(stream.required_for_live !== false);
  }

  useEffect(() => {
    refresh().catch(problem => setError(problem instanceof Error ? problem.message : 'Status request failed'));
  }, [api]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (available.length && !available.some(item => item.instrument_id === instrument)) {
      setInstrument(text(available[0].instrument_id));
    }
  }, [available, instrument]);

  async function run(path: string, body?: unknown) {
    setBusy(true);
    setError('');
    try {
      const response = await api(path, body);
      setResult(response);
      await refresh();
      return response;
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : 'Request failed');
    } finally {
      setBusy(false);
    }
  }

  function parse(value: string, label: string): Row | null {
    try {
      const decoded = JSON.parse(value);
      if (!decoded || Array.isArray(decoded) || typeof decoded !== 'object') throw new Error();
      return decoded;
    } catch {
      setError(`${label} must be a JSON object.`);
      return null;
    }
  }

  function importReference(event: FormEvent) {
    event.preventDefault();
    const payload = parse(referenceJson, 'Reference import');
    if (payload) run('/advanced/reference', { ...payload, password, otp });
  }

  const executionModels = rows('execution_models');
  const models = rows('models');

  return <>
    {error && <div role="alert" className="error">{error}</div>}
    <div className="columns">
      <section className="card">
        <h2>Neural ensemble research</h2>
        <p className="muted">Three compact members, chronological splits, calibration and disagreement abstention. Training creates a candidate only; it cannot activate live trading.</p>
        <div className="formgrid">
          <div><label htmlFor="advanced-venue">Venue</label><select id="advanced-venue" value={venue} onChange={event => setVenue(event.target.value)}><option>UPSTOX</option><option>COINDCX</option></select></div>
          <div><label htmlFor="advanced-instrument">Instrument</label><select id="advanced-instrument" value={instrument} onChange={event => setInstrument(event.target.value)}>{available.map(item => <option key={text(item.instrument_id)} value={text(item.instrument_id)}>{text(item.instrument_id)}</option>)}</select></div>
          <div><label htmlFor="advanced-timeframe">Timeframe</label><input id="advanced-timeframe" value={timeframe} onChange={event => setTimeframe(event.target.value)}/></div>
        </div>
        <div className="actions section"><button disabled={busy} onClick={() => run('/models/train', { venue, instrument_id: instrument, timeframe, horizon: 5, family: 'ensemble' })}>Train neural ensemble</button><button disabled={busy} onClick={() => run('/backtests', { venue, instrument_id: instrument, timeframe })}>Backtest current candidate</button></div>
        <p className="small muted">For context strategies, use the background study under Operations. It collects history, trains and validates each candidate without keeping this page open.</p>
        <h3 className="section">Recent model registry</h3><Records rows={models} fields={['venue', 'family', 'status', 'metrics']}/>
      </section>

      <section className="card">
        <h2>Execution-cost learning</h2>
        <p className="muted">Uses observed fill outcomes to reduce, reprice or reject an already risk-approved plan. It can never increase risk.</p>
        <button disabled={busy} onClick={() => run('/advanced/execution/train', { venue })}>Train execution-cost model</button>
        <Records rows={executionModels} fields={['venue', 'mode', 'status', 'metrics']}/>
        <div className="actions section">{executionModels.filter(model => model.status === 'CANDIDATE').map(model => <button key={text(model.id)} disabled={busy || !password} onClick={() => run(`/advanced/execution/${model.id}/approve`, { password, otp, mode: 'PAPER' })}>Approve PAPER {text(model.id).slice(0, 8)}</button>)}</div>
      </section>
    </div>

    <section className="card section">
      <h2>Corporate actions, FX and actual charge statements</h2>
      <p className="muted">Import only reviewed records with HTTPS evidence. IDs are immutable and corrections require new records. This does not verify legal or tax treatment.</p>
      <form onSubmit={importReference}>
        <label htmlFor="advanced-password">Owner review password</label><input id="advanced-password" type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)}/>
        <label htmlFor="advanced-otp" className="section">Fresh authenticator code</label><input id="advanced-otp" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={otp} onChange={event => setOtp(event.target.value)}/>
        <label htmlFor="reference-import" className="section">Reference import JSON</label><textarea id="reference-import" rows={14} value={referenceJson} onChange={event => setReferenceJson(event.target.value)}/>
        <div className="actions section"><button disabled={busy || !password}>Import reviewed records</button><button type="button" disabled={busy} onClick={() => run('/advanced/reconcile', {})}>Resolve due actions and asset charges</button></div>
      </form>
      <div className="columns section"><div><h3>Corporate actions</h3><Records rows={rows('corporate_actions')} fields={['id', 'instrument_id', 'kind', 'effective_at', 'status']}/></div><div><h3>Charge resolutions</h3><Records rows={rows('charge_resolutions')} fields={['fill_id', 'fee_asset', 'fee_amount', 'status']}/></div></div>
    </section>

    <div className="columns section">
      <section className="card">
        <h2>Adjusted research and tax scenario</h2>
        <p className="muted">Adjusted candles are a research view only; raw executable prices stay unchanged. Tax output requires reviewed effective rules and complete basis/charges.</p>
        <div className="actions"><button disabled={busy} onClick={() => run(`/advanced/adjusted-candles?venue=${encodeURIComponent(venue)}&instrument_id=${encodeURIComponent(instrument)}&timeframe=${encodeURIComponent(timeframe)}`)}>Load adjusted candles</button></div>
        <label htmlFor="tax-start" className="section">Scenario start (UTC)</label><input id="tax-start" value={taxStart} onChange={event => setTaxStart(event.target.value)}/>
        <label htmlFor="tax-end" className="section">Scenario end (UTC)</label><input id="tax-end" value={taxEnd} onChange={event => setTaxEnd(event.target.value)}/>
        <button className="section" disabled={busy} onClick={() => run(`/advanced/tax-report?venue=${encodeURIComponent(venue)}&start=${encodeURIComponent(taxStart)}&end=${encodeURIComponent(taxEnd)}`)}>Calculate reviewed tax scenario</button>
      </section>

      <section className="card">
        <h2>Market streams and replay</h2>
        <p className="muted">Streams use the saved automation watchlist. Replay is synthetic and accepted only in PAPER/REPLAY mode.</p>
        <label><input type="checkbox" checked={streamsEnabled} onChange={event => setStreamsEnabled(event.target.checked)}/> Enable read-only market streams</label>
        <label><input type="checkbox" checked={streamsRequired} onChange={event => setStreamsRequired(event.target.checked)}/> Require healthy recovered streams for live readiness</label>
        <button className="section" disabled={busy} onClick={() => run('/streaming/config', { enabled: streamsEnabled, required_for_live: streamsRequired })}>Save stream configuration</button>
        <label htmlFor="replay-json" className="section">Synthetic replay JSON</label><textarea id="replay-json" rows={8} value={replayJson} onChange={event => setReplayJson(event.target.value)}/>
        <button className="section" disabled={busy} onClick={() => { const payload = parse(replayJson, 'Replay'); if (payload) run('/streaming/replay', payload); }}>Run bounded replay</button>
        <h3 className="section">Feed health</h3><Records rows={rows('feed_health')} fields={['venue', 'instrument_id', 'healthy', 'recovered', 'reason']}/>
        <p className="small muted">Pending durable stream events: {text(status.pending_stream_events ?? 0)}</p>
      </section>
    </div>

    <section className="card section"><h2>Leadership and last operation</h2><pre className="json">{JSON.stringify(result ?? status.leadership ?? {}, null, 2)}</pre></section>
  </>;
}

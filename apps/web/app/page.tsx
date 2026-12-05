'use client';

import { FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, requestApi } from './api';
import Operations from './operations';
import Advanced from './advanced';
import TradingHistory from './history';
import ModeControl from './mode-control';
import DecisionDashboard from './decision-dashboard';
import RiskSettings from './risk-settings';

type Row = Record<string, unknown>;
type Snapshot = {
  mode: string; as_of: string; equity: string; available_cash: string;
  net_realised_pnl: string; fees: string; tds_credit: string;
  accounts: Row[]; positions: Row[]; orders: Row[]; trades: Row[];
  decisions: Row[]; controls: Row[]; policy: Row; models: Row[];
  instruments: Row[]; quotes: Row[]; news: Row[];
};
type Session = { username: string; csrf: string };
const tabs = ['Overview', 'Positions', 'Orders', 'Research', 'Risk & controls', 'News', 'Audit & exports','Automation & security','Advanced platform','Real Trading History','AI Decision'];
const txt = (x: unknown) => x === null || x === undefined ? '—' : typeof x === 'object' ? JSON.stringify(x) : String(x);
const number = (x: unknown) => Number(x ?? 0);
const rupee = (x: unknown) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(number(x));

function Table({ rows, fields }: { rows: Row[]; fields: string[] }) {
  if (!rows.length) return <div className="empty">No records yet. Activity appears here as it occurs.</div>;
  return <div className="tablewrap"><table><thead><tr>{fields.map(k => <th key={k}>{k.replaceAll('_', ' ')}</th>)}</tr></thead><tbody>{rows.map((row, i) => <tr key={txt(row.id ?? i)}>{fields.map(k => <td key={k} title={txt(row[k])}>{txt(row[k]).slice(0, 85)}</td>)}</tr>)}</tbody></table></div>;
}

function EquityChart({ trades, initial }: { trades: Row[]; initial: number }) {
  const sorted = [...trades].sort((a, b) => txt(a.ts).localeCompare(txt(b.ts)));
  const values = [initial];
  sorted.forEach(t => values.push(values[values.length - 1] + number(t.net_pnl)));
  if (values.length === 1) values.push(initial);
  const low = Math.min(...values) - 2, high = Math.max(...values) + 2;
  const points = values.map((v, i) => `${20 + i / (values.length - 1) * 660},${185 - (v - low) / (high - low) * 155}`).join(' ');
  return <svg className="chart" viewBox="0 0 700 210" role="img" aria-label="Realised paper equity, from recorded closed trades">
    <defs><linearGradient id="area" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#76acff" stopOpacity=".2"/><stop offset="100%" stopColor="#76acff" stopOpacity="0"/></linearGradient></defs>
    {[35, 85, 135, 185].map(y => <line key={y} x1="20" x2="680" y1={y} y2={y} stroke="#233044" strokeDasharray="4 5"/>)}
    <polygon points={`20,200 ${points} 680,200`} fill="url(#area)"/><polyline points={points} stroke="#8cb8ff" strokeWidth="2.5" fill="none"/>
    <text x="25" y="25" fill="#8d9cb4" fontSize="11">Recorded closed-trade P&amp;L only</text>
    <text x="25" y="205" fill="#8d9cb4" fontSize="10">START</text><text x="650" y="205" fill="#8d9cb4" fontSize="10">LATEST</text>
  </svg>;
}

export default function Home() {
  const [session, setSession] = useState<Session | null>(null);
  const [checked, setChecked] = useState(false);
  const [setup, setSetup] = useState(true);
  const [data, setData] = useState<Snapshot | null>(null);
  const [readiness, setReadiness] = useState<Row[]>([]);
  const [readinessError, setReadinessError] = useState('');
  const [readinessLoading, setReadinessLoading] = useState(false);
  const [readinessVersion, setReadinessVersion] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [signingOut, setSigningOut] = useState(false);
  const snapshotRequest = useRef<Promise<void> | null>(null);
  const snapshotController = useRef<AbortController | null>(null);
  const [tab, setTab] = useState('Overview');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [otp,setOtp]=useState('');
  const [useRecovery,setUseRecovery]=useState(false);
  const [recoveryCodes,setRecoveryCodes]=useState<string[]>([]);
  const [venue, setVenue] = useState('UPSTOX');
  const [instrument, setInstrument] = useState('PAPER_EQ');
  const [result, setResult] = useState<Row | null>(null);
  const [audit, setAudit] = useState<Row[]>([]);
  const [order, setOrder] = useState({ limit_price: '100.10', quantity: '1', stop_price: '99.00', target_price: '102.00' });
  const [news, setNews] = useState({ title: '', url: '', text: '' });

  const api = useCallback(async (path: string, body?: unknown, signal?: AbortSignal) => {
    try { return await requestApi(path, body, session?.csrf, signal); }
    catch (error) {
      if (!signal?.aborted && error instanceof ApiError && error.status === 401 && path !== '/auth/login') {
        setSession(null);
        setData(null);
      }
      throw error;
    }
  }, [session?.csrf]);

  useEffect(() => {
    const controller = new AbortController();
    requestApi('/auth/me', undefined, '', controller.signal).then(user => {
      if (!controller.signal.aborted) setSession(user);
    }).catch(error => {
      if (!controller.signal.aborted && !(error instanceof ApiError && error.status === 401)) setError(error.message);
    }).finally(() => { if (!controller.signal.aborted) setChecked(true); });
    requestApi('/auth/setup-status', undefined, '', controller.signal).then(result => {
      if (!controller.signal.aborted) setSetup(result.owner_configured);
    }).catch(() => {});
    return () => controller.abort();
  }, []);

  const refresh = useCallback((): Promise<void> => {
    if (!session) return Promise.resolve();
    if (snapshotRequest.current) return snapshotRequest.current;
    const controller = new AbortController();
    snapshotController.current = controller;
    setLoading(true);
    const pending = (async () => {
      try {
        const snapshot = await api('/status', undefined, controller.signal);
        if (!controller.signal.aborted) { setData(snapshot); setLoadError(''); }
      } catch (error) {
        if (!controller.signal.aborted) setLoadError(error instanceof Error ? error.message : 'Account data could not be loaded.');
      } finally {
        if (snapshotController.current === controller) {
          snapshotRequest.current = null;
          snapshotController.current = null;
          setLoading(false);
        }
      }
    })();
    snapshotRequest.current = pending;
    return pending;
  }, [session?.username, api]);

  useEffect(() => {
    if (!session) { setData(null); setLoadError(''); setReadiness([]); return; }
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      await refresh();
      if (active) timer = setTimeout(poll, 15000);
    }
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
      snapshotController.current?.abort();
      snapshotController.current = null;
      snapshotRequest.current = null;
    };
  }, [session?.username, refresh]);

  useEffect(() => {
    if (!session || tab !== 'Risk & controls') return;
    const controller = new AbortController();
    setReadinessLoading(true);
    setReadinessError('');
    api('/readiness', undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setReadiness(result.venues);
    }).catch(error => {
      if (!controller.signal.aborted) { setReadiness([]); setReadinessError(error.message); }
    }).finally(() => { if (!controller.signal.aborted) setReadinessLoading(false); });
    return () => controller.abort();
  }, [session?.username, tab, api, readinessVersion]);

  async function signOut() {
    setSigningOut(true);
    setError('');
    try {
      await api('/auth/logout', {});
      setSession(null); setData(null); setReadiness([]); setAudit([]); setResult(null); setMessage('');
    } catch (error) { setError(error instanceof Error ? error.message : 'Sign out failed. Please retry.'); }
    finally { setSigningOut(false); }
  }

  async function action(path: string, body: unknown = {}) {
    setBusy(true); setError(''); setMessage('');
    try {
      const response = await api(path, body);
      setResult(response); setMessage(response.reason ? txt(response.reason) : 'Action recorded.');
      await refresh();
      return response;
    } catch (e) { setError(e instanceof Error ? e.message : 'Request failed'); }
    finally { setBusy(false); }
  }

  async function login(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    try { setSession(await api('/auth/login', { username, password,otp,recovery:useRecovery })); setPassword('');setOtp('');setTab('Overview'); }
    catch (e) { setError(e instanceof Error ? e.message : 'Login failed'); }
    finally { setBusy(false); }
  }

  if (!checked) return <div className="login muted">Connecting to the trading core…</div>;
  if (!session) return <main className="login card">
    <div className="brand"><span className="brandmark">A</span>ARIXA <span className="muted">/ TRADING</span></div>
    <div className="eyebrow">Private research workspace</div><h1>Welcome back.</h1><p className="muted">Sign in to manage your research, paper trades and risk controls.</p>
    {!setup && <div className="notice warn">Create your owner account first: run <code>python -m app.cli init-admin</code> in services/trading-core, or set ADMIN_PASSWORD before first startup.</div>}
    {recoveryCodes.length>0 && <div className="notice warn"><strong>Save your recovery codes privately before continuing.</strong><pre className="json">{recoveryCodes.join('\n')}</pre><button onClick={()=>setRecoveryCodes([])}>I have saved the codes</button></div>}
    <form onSubmit={login}><label htmlFor="username">Username</label><input id="username" autoComplete="username" value={username} onChange={e => setUsername(e.target.value)} required/><label htmlFor="password">Password</label><input id="password" type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} required/><label htmlFor="login-otp">Authenticator code (when enabled)</label><input id="login-otp" autoComplete="one-time-code" value={otp} onChange={e=>setOtp(e.target.value)}/><label><input type="checkbox" checked={useRecovery} onChange={e=>setUseRecovery(e.target.checked)}/> Use a recovery code</label>{error && <div className="error">{error}</div>}<button className="primary" disabled={busy||recoveryCodes.length>0}>{busy ? 'Signing in…' : 'Open workspace →'}</button></form>
    <p className="small muted">Paper mode starts with ₹2,000 total virtual capital. Trading returns are uncertain.</p>
  </main>;

  return <div className="shell">
    <aside className="sidebar"><div className="brand"><span className="brandmark">A</span>ARIXA</div><div className="subbrand">TRADING RESEARCH</div><nav className="nav">{tabs.map((t, i) => <button className={tab === t ? 'selected' : ''} key={t} onClick={() => { setTab(t); setResult(null); setError(''); setMessage(''); if (t === 'Audit & exports') api('/records/audit?limit=100').then(r => setAudit(r.items)).catch(e => setError(e.message)); }}><span className="muted">{String(i + 1).padStart(2, '0')}　</span>{t}</button>)}</nav><div className="navsmall"><div className="connection"><span>Risk Guardian</span><span className="positive">Enforced</span></div><div className="connection"><span>Owner</span><span>{session.username}</span></div></div></aside>
    <main className="main"><header className="topbar"><div><div className="eyebrow">Your controlled trading workspace</div><h1>{tab}</h1><span className="muted small">{data ? new Date(data.as_of).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) : loading ? 'Loading account state…' : 'Account data unavailable'}</span></div><div className="actions"><ModeControl mode={data?.mode ?? 'PAPER'} api={api} onChanged={async mode=>{await refresh();setTab(['LIVE','LIVE_CANARY'].includes(mode)?'Real Trading History':'Overview');}}/><span className="pill amber"><span className="dot"/>{data?.mode ?? 'PAPER'} MODE</span><button disabled={loading} onClick={() => { refresh(); if (tab === 'Risk & controls') setReadinessVersion(value => value + 1); }}>{loading ? 'Refreshing…' : 'Refresh'}</button><button className="danger" disabled={busy} onClick={() => { if (confirm('Halt all new paper entries and cancel pending paper entries? Protective exits remain available.')) action('/control/GLOBAL/kill', { reason: 'Owner emergency halt from dashboard' }); }}>Halt entries</button><button disabled={signingOut} onClick={signOut}>{signingOut ? 'Signing out…' : 'Sign out'}</button></div></header>
    {error && <div role="alert" className="error">{error}</div>}{message && <div className="success">{message}</div>}
    {data && loadError && <div role="alert" className="notice warn">{loadError} Showing the last received account data.</div>}
    {!data ? <section className="card" aria-live="polite">{loading ? <p className="muted">Loading account records…</p> : <><h2>Account data unavailable</h2><p>{loadError || 'The backend has not returned account records yet.'}</p><button onClick={() => refresh()}>Retry connection</button></>}</section> : <>
      {tab === 'Risk & controls' && readinessLoading && <div role="status" className="notice">Checking live readiness…</div>}
      {tab === 'Risk & controls' && readinessError && <div role="alert" className="notice warn">{readinessError} Live readiness is unavailable. <button onClick={() => setReadinessVersion(value => value + 1)}>Retry readiness check</button></div>}
      {tab === 'Automation & security' && <Operations api={api} instruments={data.instruments} mode={data.mode} onRecovery={codes=>{setRecoveryCodes(codes);setSession(null);}}/>}
      {tab === 'Advanced platform' && <Advanced api={api} instruments={data.instruments}/>}
      {tab === 'AI Decision' && <DecisionDashboard api={api} instruments={data.instruments}/>}
      {tab === 'Risk & controls' && <RiskSettings policy={data.policy} api={api} onSaved={refresh}/>}
      {tab === 'Real Trading History' && <TradingHistory api={api}/>}
      {tab === 'Overview' && <>
        {['LIVE','LIVE_CANARY'].includes(data.mode) && <div className="notice warn">This overview shows virtual paper history. Actual broker positions, orders and protection appear under Automation &amp; security.</div>}
        <div className="stats">{[['Economic equity', rupee(data.equity), 'Includes recorded TDS credit'], ['Available cash', rupee(data.available_cash), 'After active order reservations'], ['Realised net P&L', rupee(data.net_realised_pnl), 'After entry and exit fees; before income tax'], ['Transaction fees', rupee(data.fees), 'Separate from TDS withholding']].map(([title, value, detail]) => <div className="stat" key={title}><div className="eyebrow">{title}</div><div className="number">{value}</div><span className="muted">{detail}</span></div>)}</div>
        <div className="columns"><section className="card"><div className="cardhead"><h2>Paper performance</h2><span className="tag">Closed trades</span></div><EquityChart trades={data.trades} initial={data.accounts.reduce((sum, a) => sum + number(a.initial_capital), 0)}/><div className="legend"><span>{data.trades.length} recorded closures</span><span>Unrealised marks shown in economic equity</span></div></section><section className="card"><div className="cardhead"><h2>Capital by venue</h2><span className="tag">Separate cash pools</span></div>{data.accounts.map(a => <div className="account" key={txt(a.venue)}><div className="row"><h3>{txt(a.venue)}</h3><span className="number">{rupee(a.equity)}</span></div><div className="row small muted"><span>Available {rupee(a.available_cash)}</span><span>TDS credit {rupee(a.tds_credit)}</span></div><div className="riskbar"><div style={{ width: `${Math.min(100, number(a.reserved_cash) / Math.max(1, number(a.initial_capital)) * 100)}%` }}/></div><span className="small muted">Reserved {rupee(a.reserved_cash)} · Daily P&amp;L {rupee(a.daily_pnl)}</span></div>)}</section></div>
        <section className="card"><div className="cardhead"><h2>Latest decisions</h2><button disabled={busy} onClick={() => action('/paper/demo')}>Load synthetic research data</button></div><Table rows={data.decisions.slice(0, 8)} fields={['venue', 'instrument_id', 'decision', 'reason', 'planned_risk']}/></section>
        <div className="notice">Paper accounts contain virtual money. The ₹2 lakh monthly figure is a goal; it does not drive position sizes or force trades. Synthetic data is labelled and excluded from real strategy validation.</div>
      </>}

      {tab === 'Positions' && <section className="card"><div className="cardhead"><h2>Open paper positions</h2><span className="tag">Exits remain available during entry locks</span></div><Table rows={data.positions} fields={['venue', 'instrument_id', 'quantity', 'average_entry', 'stop_price', 'target_price', 'protection']}/><div className="actions section">{data.positions.map(p => <button key={txt(p.id)} disabled={busy} onClick={() => action(`/positions/${p.id}/close`)}>Plan exit: {txt(p.instrument_id)}</button>)}</div><p className="muted small">A planned exit fills only when a subsequent suitable quote arrives. Synthetic stops depend on this paper runtime.</p></section>}

      {tab === 'Orders' && <><div className="columns"><section className="card"><h2>Test the paper execution path</h2><p className="muted small">Uses server balances, risk limits and instrument metadata. Load synthetic research data from Overview first.</p><form onSubmit={e => { e.preventDefault(); action('/paper/orders', { venue, instrument_id: instrument, request_id: crypto.randomUUID(), ...order }); }}><div className="formgrid"><div><label>Venue</label><select value={venue} onChange={e => { setVenue(e.target.value); setInstrument(e.target.value === 'UPSTOX' ? 'PAPER_EQ' : 'PAPER_COIN'); }}><option>UPSTOX</option><option>COINDCX</option></select></div><div><label>Instrument</label><input value={instrument} onChange={e => setInstrument(e.target.value)}/></div>{Object.entries(order).map(([key, value]) => <div key={key}><label>{key.replaceAll('_', ' ')}</label><input required value={value} onChange={e => setOrder({ ...order, [key]: e.target.value })}/></div>)}<button className="primary full" disabled={busy}>Submit paper order for risk check</button></div></form></section><section className="card"><h2>Advance a synthetic quote</h2><p className="muted">Send another labelled paper quote to test fills, partial ownership and exits. No broker order is sent.</p><div className="formgrid"><div><label>Bid</label><input id="tick-bid" defaultValue="99.98"/></div><div><label>Ask</label><input id="tick-ask" defaultValue="100.00"/></div><div><label>Visible quantity</label><input id="tick-qty" defaultValue="1000"/></div></div><button className="section" disabled={busy} onClick={() => action('/paper/quote', { venue, instrument_id: instrument, bid: (document.getElementById('tick-bid') as HTMLInputElement).value, ask: (document.getElementById('tick-ask') as HTMLInputElement).value, available_quantity: (document.getElementById('tick-qty') as HTMLInputElement).value, event_id: crypto.randomUUID(), ts: new Date().toISOString() })}>Send synthetic quote</button>{result && <pre className="json">{JSON.stringify(result, null, 2)}</pre>}</section></div><section className="card"><h2>Order history</h2><Table rows={data.orders} fields={['venue', 'instrument_id', 'side', 'quantity', 'filled_quantity', 'status', 'reserved_cash']}/><div className="actions section">{data.orders.filter(o => ['ACKNOWLEDGED', 'PARTIALLY_FILLED'].includes(txt(o.status))).map(o => <button key={txt(o.id)} disabled={busy} onClick={() => action(`/orders/${o.id}/cancel`)}>Cancel {txt(o.side)} {txt(o.instrument_id)}</button>)}</div></section></>}

      {tab === 'Research' && <><div className="columns"><section className="card"><h2>Research laboratory</h2><p className="muted">Chronological training, separate calibration, purged boundaries and untouched holdout. Candidate models cannot trade live.</p><label>Research instrument</label><select value={`${venue}:${instrument}`} onChange={e => { const [v, ...rest] = e.target.value.split(':'); setVenue(v); setInstrument(rest.join(':')); }}>{data.instruments.map(i => <option key={`${i.venue}:${i.instrument_id}`} value={`${i.venue}:${i.instrument_id}`}>{txt(i.venue)} · {txt(i.instrument_id)}</option>)}</select><div className="actions section"><button disabled={busy} onClick={() => action('/models/train', { venue, instrument_id: instrument, timeframe: '15m', horizon: 5 })}>Train candidate</button><button disabled={busy} onClick={() => action('/backtests', { venue, instrument_id: instrument, timeframe: '15m' })}>Run baseline backtest</button></div><div className="notice warn">Synthetic results test engineering only. Costs below use configurable paper assumptions, not verified broker charges.</div>{result && <pre className="json">{JSON.stringify(result, null, 2)}</pre>}</section><section className="card"><h2>Import your historical candles</h2><p className="muted small">Upload a JSON array with venue, instrument_id, timeframe, ts (UTC), open, high, low, close and volume. Up to 20,000 closed candles per batch.</p><input type="file" accept="application/json,.json" onChange={async e => { const file = e.target.files?.[0]; if (!file) return; try { const rows = JSON.parse(await file.text()); await action('/data/import', { rows }); } catch (x) { setError(x instanceof Error ? x.message : 'Invalid file'); } }}/><h3 className="section">Venue metadata</h3><div className="actions">{['UPSTOX', 'COINDCX'].map(v => <button key={v} disabled={busy} onClick={() => action(`/venues/${v}/sync`)}>Sync {v}</button>)}</div><p className="small muted">Read-only integrations need current account access and permitted data. No live order tests are performed.</p></section></div><section className="card"><h2>Model registry</h2><Table rows={data.models.map(m => ({ ...m, sources: txt(m.sources) }))} fields={['venue', 'instrument_id', 'status', 'sources', 'live_eligible']}/><div className="actions section">{data.models.filter(m => m.status === 'CANDIDATE').map(m => <button disabled={busy} key={txt(m.id)} onClick={() => action(`/models/${m.id}/promote-paper`)}>Select paper model {txt(m.id).slice(0, 8)}</button>)}</div></section></>}

      {tab === 'Risk & controls' && <><div className="columns"><section className="card"><h2>Persistent controls</h2>{data.controls.map(c => <div className="account" key={txt(c.scope)}><div className="row"><h3>{txt(c.scope)}</h3><span className="statuslabel">{txt(c.state)}</span></div><p className="muted small">{txt(c.reason)}</p><div className="actions"><button disabled={busy} onClick={() => action(`/control/${c.scope}/pause`, { reason: 'Owner pause from dashboard' })}>Pause entries</button><button disabled={busy} onClick={() => { if (c.latched) { const pwd = prompt('Re-enter your owner password to review and rearm paper controls. Current loss breaches can relock immediately.'); if (pwd) action(`/control/${c.scope}/rearm`, { reason: 'Owner reviewed paper account', password: pwd }); } else action(`/control/${c.scope}/resume`, { reason: 'Owner resumed paper entries' }); }}>Resume / rearm</button></div></div>)}<button className="section" disabled={busy} onClick={() => action('/reconcile')}>Reconcile ledger and paper account</button></section><section className="card"><h2>Current policy</h2><Table rows={Object.entries(data.policy).map(([key, value]) => ({ rule: key, value }))} fields={['rule', 'value']}/></section></div>{readiness.map(r => <section className="card section" key={txt(r.venue)}><div className="cardhead"><h2>{txt(r.venue)} live readiness</h2><span className="pill amber">{r.ready ? 'EVIDENCE PASSED' : 'BLOCKED'}</span></div><div className="checks">{Object.entries(r.checks as Row).map(([key, value]) => <div className="check" key={key}><span>{key.replaceAll('_', ' ')}</span><span className={value ? 'positive' : 'muted'}>{value ? 'Verified' : 'Required'}</span></div>)}</div></section>)}</>}

      {tab === 'News' && <div className="columns"><section className="card"><h2>News intelligence journal</h2><p className="muted small">Records the first time this system saw the text. The current keyword classifier is unvalidated and does not issue trading instructions.</p><form onSubmit={e => { e.preventDefault(); action('/news', { ...news, published_at: new Date().toISOString(), entities: [instrument] }); }}><label>Title</label><input required value={news.title} onChange={e => setNews({ ...news, title: e.target.value })}/><label className="section">Source HTTPS URL</label><input required type="url" value={news.url} onChange={e => setNews({ ...news, url: e.target.value })}/><label className="section">Article text</label><textarea required rows={8} value={news.text} onChange={e => setNews({ ...news, text: e.target.value })}/><button className="primary section" disabled={busy}>Record and classify</button></form></section><section className="card"><h2>Recorded events</h2>{data.news.length ? data.news.map(n => <article className="account" key={txt(n.id)}><span className="tag">{txt(n.sentiment)}</span><h3 className="section">{txt(n.title)}</h3><p className="small muted">First seen {new Date(txt(n.first_seen_at)).toLocaleString()}</p><a href={txt(n.url)} target="_blank" rel="noreferrer">View source ↗</a></article>) : <div className="empty">No news ingested.</div>}</section></div>}

      {tab === 'Audit & exports' && <><section className="card"><div className="cardhead"><h2>Financial exports</h2><span className="tag">Recorded evidence</span></div><div className="actions">{['trades', 'fills', 'orders', 'ledger'].map(k => <a key={k} href={`/api/export/${k}.csv`}>Download {k}.csv ↗　</a>)}</div><p className="small muted">Exports preserve fees and tax withholding separately. Income-tax estimates require reviewed account rules.</p></section><section className="card section"><h2>Audit trail</h2><Table rows={[...audit].reverse()} fields={['seq', 'ts', 'actor', 'action', 'hash']}/></section></>}
    </>}<footer className="footer">ARIXA TRADING RESEARCH · Server-side state · No guaranteed income · {data?.mode ?? 'PAPER'}</footer></main>
  </div>;
}

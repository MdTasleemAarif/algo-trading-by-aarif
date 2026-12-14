'use client';
import { FormEvent, useEffect, useRef, useState } from 'react';
import UpstoxQr from './upstox-qr';
type Row = Record<string, unknown>;
type Api = (path: string, body?: unknown) => Promise<any>;
const text = (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);
const evidenceKinds = ['compliance','fee_schedule','tax_review','static_ip','native_protection','account_permissions','execution_contracts','reconciliation','restore_drill','alerts','strategy_holdout','paper_evaluation','resource_budget'];

function Records({ rows, fields }: { rows: Row[]; fields: string[] }) {
  return <div className="tablewrap"><table><thead><tr>{fields.map(f=><th key={f}>{f.replaceAll('_',' ')}</th>)}</tr></thead><tbody>{rows.map((r,i)=><tr key={text(r.id ?? i)}>{fields.map(f=><td key={f}>{text(r[f])}</td>)}</tr>)}</tbody></table>{!rows.length && <p className="muted">No broker records yet.</p>}</div>;
}

export default function Operations({ api, instruments, mode, onRecovery }: { api: Api; instruments: Row[]; mode: string; onRecovery: (codes: string[])=>void }) {
  const [live,setLive]=useState<Row>({});
  const [worker,setWorker]=useState<Row>({});
  const [mfa,setMfa]=useState<Row>({});
  const [pending,setPending]=useState<Row|null>(null);
  const [result,setResult]=useState<Row|null>(null);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [password,setPassword]=useState('');
  const [otp,setOtp]=useState('');
  const [venue,setVenue]=useState('UPSTOX');
  const [watchlist,setWatchlist]=useState('[]');
  const [enabled,setEnabled]=useState(false);
  const [kind,setKind]=useState('compliance');
  const [source,setSource]=useState('');
  const [notes,setNotes]=useState('');
  const [allocation,setAllocation]=useState('1000');
  const [paperUpstox,setPaperUpstox]=useState(false);
  const [paperCoin,setPaperCoin]=useState(true);
  const [paperCount,setPaperCount]=useState(10);
  const [paperToken,setPaperToken]=useState('');
  const [paperTokenExpiry,setPaperTokenExpiry]=useState('');
  const [paperTokenKind,setPaperTokenKind]=useState('ANALYTICS');
  const [tokenHealth,setTokenHealth]=useState<Row>({});
  const [study,setStudy]=useState<Row>({});
  const [autoAuth,setAutoAuth]=useState<Row>({});
  const [brokerKey,setBrokerKey]=useState('');
  const [brokerPin,setBrokerPin]=useState('');
  const [brokerTotpSecret,setBrokerTotpSecret]=useState('');
  const [autoAuthEnabled,setAutoAuthEnabled]=useState(false);
  const [authOpen,setAuthOpen]=useState(false);
  const [qrRevision,setQrRevision]=useState(0);
  const loaded = useRef(false);

  async function refresh() {
    const [l,w,m,s,v,a]=await Promise.all([api('/live/status'),api('/automation/status'),api('/auth/mfa/status'),api('/research/context-study'),api('/venues/status'),api('/venues/UPSTOX/auto-auth')]);
    setLive(l);setWorker(w);setMfa(m);
    setAutoAuth(a);
    setStudy(s);setTokenHealth(v.items?.find((item:Row)=>item.venue==='UPSTOX')??{});
    if (!loaded.current) {
      setEnabled(Boolean(w.configuration?.enabled));
      setWatchlist(JSON.stringify(w.configuration?.watchlist ?? [], null, 2));
      loaded.current = true;
    }
  }
  useEffect(()=>{ refresh().catch(e=>setError(e.message)); },[api]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(()=>{
    if(!authOpen)return;
    let active=true;
    let timer:ReturnType<typeof setTimeout>;
    async function poll(){
      try{const status=await api('/venues/UPSTOX/auto-auth');if(active)setAutoAuth(status);}
      catch(e){if(active)setError(e instanceof Error?e.message:'Connection status unavailable');}
      if(active)timer=setTimeout(poll,30000);
    }
    poll();
    return()=>{active=false;clearTimeout(timer);};
  },[api,authOpen]);
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const [status,research] = await Promise.all([api('/automation/status'),api('/research/context-study')]);
        if (active) {setWorker(status);setStudy(research);}
      } catch (error) { if (active) setError(error instanceof Error ? error.message : 'Automation status unavailable'); }
      if (active) timer = setTimeout(poll, 5000);
    }
    timer = setTimeout(poll, 3000);
    return () => { active = false; clearTimeout(timer); };
  }, [api]);
  async function run(path:string,body:unknown={}) {
    setBusy(true);setError('');
    try { const r=await api(path,body);setResult(r);await refresh();return r; }
    catch(e) { setError(e instanceof Error?e.message:'Request failed'); }
    finally {setBusy(false);setPassword('');setOtp('');}
  }
  function submit(event:FormEvent,path:string,body:unknown) { event.preventDefault();run(path,body); }
  const rows=(key:string)=>(live[key] as Row[]|undefined)??[];
  const setup = (worker.setup as Row | undefined) ?? {};
  const configuration = (worker.configuration as Row | undefined) ?? {};
  const cycle = (worker.worker as Row | undefined) ?? {};
  const preparing = setup.state === 'RUNNING';
  const setupRows = (setup.results as Row[] | undefined) ?? [];
  const recoveryRows = (worker.recovery as Row[] | undefined) ?? [];
  const portfolio = (worker.paper_portfolio as Row | undefined) ?? {};
  const selectedRows = (configuration.watchlist as Row[] | undefined) ?? [];

  return <>
    {error && <div role="alert" className="error">{error}</div>}
    <section className="card section">
      <h2>Upstox automatic token renewal</h2>
      <p>Link your individual Upstox app once. The backend can generate a new daily trading token after expiry, store it encrypted, and use it without daily .env edits or a restart. Your backend must stay running.</p>
      <p role="status">Connection: {text(autoAuth.state??'Loading')}. Renewal {autoAuth.enabled?'enabled':'disabled'}. {autoAuth.expires_at?`Token expires ${text(autoAuth.expires_at)}.`:''}</p>
      {autoAuth.reason!=null && <p className="notice warn">Renewal needs attention: {text(autoAuth.reason)}. Recheck your Upstox setup before linking again.</p>}
      <details onToggle={e=>setAuthOpen(e.currentTarget.open)}><summary>One-time secure Upstox connection</summary>
        <p className="small muted">Enable TOTP in your Upstox account first. Enter its Base32 setup secret, not the changing six-digit code. This is separate from your dashboard authenticator. Generating a token revokes the app's previous token. Changing the link requires no active Upstox live jobs or positions.</p>
        {authOpen&&<UpstoxQr key={qrRevision} onSecret={setBrokerTotpSecret} disabled={busy}/>}
        <form onSubmit={async e=>{
          e.preventDefault();
          try{const saved=await run('/venues/UPSTOX/auto-auth/configure',{api_key:brokerKey,pin:brokerPin,totp_secret:brokerTotpSecret,enabled:autoAuthEnabled,password,otp});if(saved)setAutoAuth(saved);}
          finally{setBrokerKey('');setBrokerPin('');setBrokerTotpSecret('');setAutoAuthEnabled(false);setQrRevision(value=>value+1);}
        }}>
          <label htmlFor="upstox-auto-key">Upstox app API key</label><input id="upstox-auto-key" type="password" autoComplete="off" value={brokerKey} onChange={e=>setBrokerKey(e.target.value)} required/>
          <label htmlFor="upstox-auto-pin">Upstox six-digit PIN</label><input id="upstox-auto-pin" type="password" inputMode="numeric" autoComplete="off" minLength={6} maxLength={6} pattern="[0-9]{6}" value={brokerPin} onChange={e=>setBrokerPin(e.target.value)} required/>
          <label htmlFor="upstox-auto-secret">Upstox TOTP setup secret</label><input id="upstox-auto-secret" type="password" autoComplete="off" value={brokerTotpSecret} onChange={e=>setBrokerTotpSecret(e.target.value)} required/>
          <label><input type="checkbox" style={{width:'auto'}} checked={autoAuthEnabled} onChange={e=>setAutoAuthEnabled(e.target.checked)}/> Enable automatic daily renewal for this app</label>
          <p className="small muted">Use your owner password and, when enabled, a fresh dashboard authenticator code in the security section below. Broker secrets are never displayed after saving. Do not share them in chat or commit them to GitHub.</p>
          <button disabled={busy||!password||!brokerKey||brokerPin.length!==6||!brokerTotpSecret}>Save secure Upstox link</button>
        </form>
        <div className="actions section">
          <button disabled={busy||!password||!autoAuth.enabled} onClick={async()=>{const status=await run('/venues/UPSTOX/auto-auth/renew',{password,otp});if(status)setAutoAuth(status);}}>Check renewal now</button>
          <button disabled={busy||!password||!autoAuth.enabled} onClick={async()=>{const status=await run('/venues/UPSTOX/auto-auth/disable',{password,otp});if(status)setAutoAuth(status);}}>Disable automatic renewal</button>
        </div>
        <p className="small muted">A valid managed token is retained until expiry. Failed login credentials stop renewal for owner review; temporary failures have a limited retry policy. Linking does not activate real trading. PAPER Analytics credentials and all live authorization, risk and broker checks remain separate.</p>
        <p className="small muted"><a href="https://upstox.com/developer/api-documentation/get-token/#via-totp" target="_blank" rel="noreferrer">Official Upstox PIN/TOTP token API</a></p>
      </details>
    </section>
    {mode === 'PAPER' && <section className="card section">
      <div className="cardhead"><h2>Automatic paper trading</h2><span className="pill amber">{configuration.enabled ? 'ENABLED' : 'OFF'}</span></div>
      <p>Prepare market history, train a strategy, run a backtest, and start automatic decisions using virtual money. A trade is taken only when the signal and risk checks pass.</p>
      <details className="section"><summary>Renew Upstox PAPER market data access</summary>
        <p className="small muted">For unattended PAPER data, use the free one-year Analytics Token from Upstox Developer Apps → Analytics. It cannot place real orders. Ordinary trading tokens expire at 03:30 IST and still need daily renewal.</p>
        <form onSubmit={async e=>{e.preventDefault();try{const saved=await run('/venues/UPSTOX/paper-token',{access_token:paperToken,expires_at:paperTokenExpiry,credential_kind:paperTokenKind,password,otp});if(saved)setTokenHealth(saved);}finally{setPaperToken('');}}}>
          <label htmlFor="paper-upstox-kind">Token type</label><select id="paper-upstox-kind" value={paperTokenKind} onChange={e=>setPaperTokenKind(e.target.value)}><option value="ANALYTICS">Analytics — read only, one year</option><option value="DAILY">Trading token — expires daily</option></select>
          <label htmlFor="paper-upstox-token">Upstox access token</label><input id="paper-upstox-token" type="password" autoComplete="off" value={paperToken} onChange={e=>setPaperToken(e.target.value)} required/>
          <label htmlFor="paper-upstox-expiry" className="section">Actual expiry with timezone</label><input id="paper-upstox-expiry" placeholder="YYYY-MM-DDT03:30:00+05:30" value={paperTokenExpiry} onChange={e=>setPaperTokenExpiry(e.target.value)} required/>
          <p className="small muted">Enter your owner password and, when enabled, a fresh authenticator code in the security section below before saving.</p>
          <button disabled={busy||!password||!paperToken||!paperTokenExpiry}>Save PAPER access token</button>
        </form>
        {tokenHealth.expires_at!=null && <p role="status">{text(tokenHealth.credential_kind??'DAILY')} access: {text(tokenHealth.auth_state)}. Expires {text(tokenHealth.expires_at)}.</p>}
      </details>
      <div className="actions">
        <label><input type="checkbox" style={{width:'auto'}} checked={paperCoin} disabled={busy||preparing} onChange={e=>setPaperCoin(e.target.checked)}/> CoinDCX public market data</label>
        <label><input type="checkbox" style={{width:'auto'}} checked={paperUpstox} disabled={busy||preparing} onChange={e=>setPaperUpstox(e.target.checked)}/> Upstox (requires a current access token)</label>
        <label>Instruments per market <select aria-label="Instruments per market" value={paperCount} disabled={busy||preparing} onChange={e=>setPaperCount(Number(e.target.value))}>{Array.from({length:10},(_,i)=>i+1).map(n=><option key={n} value={n}>{n}</option>)}</select></label>
      </div>
      <p className="small muted">CoinDCX selects INR crypto pairs; Upstox selects NSE cash equities. Preparing one market retains the other market's watchlist. Selection checks active listings, affordability, current spread/depth and usable history. Each instrument needs its own trained, backtested PAPER model. Profitable signals are estimates, not guaranteed returns.</p>
      <div className="actions section">
        <button disabled={busy||preparing||Boolean(configuration.enabled)||(!paperCoin&&!paperUpstox)} onClick={async()=>{
          const venues = [...(paperCoin?['COINDCX']:[]),...(paperUpstox?['UPSTOX']:[])];
          await run('/automation/paper/setup',{venues,limit_per_venue:paperCount});
        }}>{preparing?'Preparing paper automation…':'Prepare and start PAPER'}</button>
        <button disabled={busy||!configuration.enabled} onClick={async()=>{
          const saved = configuration.watchlist ?? [];
          await run('/automation',{enabled:false,watchlist:saved});
          setEnabled(false);
        }}>Pause new automatic decisions</button>
      </div>
      {Boolean(configuration.enabled) && <p className="small muted">Pause new automatic decisions before preparing a different watchlist. Existing positions continue under protective monitoring.</p>}
      {Boolean(setup.state) && <div role="status" className="notice"><strong>Initial setup: {text(setup.state)}</strong> · {text(setup.stage)}</div>}
      {setupRows.length > 0 && <Records rows={setupRows} fields={['venue','symbol','state','reason','holdout_samples','backtest_trades']}/>}
      <h3 className="section">Current automatic decisions</h3>
      {cycle.error!=null && <div role="alert" className="notice warn">Decision scan interrupted: {text(cycle.error)}. The worker retries automatically. Last completed scan: {cycle.last_successful_at ? new Date(text(cycle.last_successful_at)).toLocaleString() : 'Not yet confirmed'}.</div>}
      <p className="small muted">Last cycle: {cycle.ts ? new Date(text(cycle.ts)).toLocaleString() : 'Waiting for the worker'}. Scanned: {text(cycle.scanned_count ?? 0)}. Eligible signals: {text(cycle.eligible_count ?? 0)}. No eligible signal can mean no trades.</p>
      <p className="small muted">Signals are ranked by estimated net return, then estimated probability. PAPER position limits: {text(portfolio.max_positions_venue ?? 1)} per market, {text(portfolio.max_positions_total ?? 2)} total; maximum planned open risk {text(portfolio.maximum_open_risk_pct ?? '0.50')}%. Cash reserve, per-trade risk and loss limits can reduce positions further.</p>
      <Records rows={(cycle.outcomes as Row[]|undefined)??[]} fields={['venue','instrument','decision','reason','model_probability_pct','estimated_net_return_pct','selection_rank']}/>
      <details className="section"><summary>Prepared watchlist ({selectedRows.length})</summary><Records rows={selectedRows} fields={['venue','instrument_id','timeframe']}/></details>
      <details className="section" open={study.state==='RUNNING'}><summary>Context strategy research and validation</summary>
        <p>Study up to 60 days of verified history for the saved watchlist. The strategy uses trend, support, candle confirmation, volume and higher timeframe alignment, with ATR stops and a minimum 2:1 price target. Tests include chronological holdouts, walk-forward periods and higher costs.</p>
        <p className="small muted">Starting this study requires validated context for new automatic entries. Existing positions retain their exit protection. A candidate becomes a PAPER strategy only after every historical validation check passes. Failed or inconclusive evidence can mean no trades. Live authorization stays separate.</p>
        <button disabled={busy||preparing||study.state==='RUNNING'||!password||!selectedRows.length} onClick={()=>run('/research/context-study',{days:60,require_context:true,password,otp})}>Run context study and require validated PAPER strategies</button>
        <p className="small muted">Use your owner password and fresh authenticator code below. Research continues on the backend after this page closes.</p>
        {study.state!=null && <p role="status">Study: {text(study.state)}. {text(study.stage)}</p>}
        <Records rows={((study.results as Row[]|undefined)??[]).map(r=>({...r,blockers:(r.validation as {blockers?:string[]}|undefined)?.blockers?.join(', ')}))} fields={['venue','instrument_id','state','reason','trade_count','net_pnl','profit_factor','blockers']}/>
        <p className="small muted">P&amp;L here is a historical simulation for an isolated ₹1,000 allocation, after the recorded trading-cost assumptions. It is separate from actual broker profits and combined portfolio results. Historical spreads are assumed; fees and future returns can differ.</p>
      </details>
      {recoveryRows.length > 0 && <><h3 className="section">Automatic PAPER model recovery</h3><p className="small muted">Changed training history pauses entries while a replacement is trained and backtested. Failed recovery waits before retrying; it cannot approve real trading.</p><Records rows={recoveryRows} fields={['venue','instrument_id','state','stage','reason','retry_at']}/></>}
      <p className="small muted">Virtual capital stays separate from broker balances. Stop, target, freshness, allocation and loss limits remain active. The backend must stay running. An AWS deployment continues when your laptop is off; a local backend stops with your laptop.</p>
    </section>}
    <div className="columns"><section className="card"><h2>Automation watchlist</h2><p className="muted">Select up to 10 permitted instruments per market, 20 total. Scanning more instruments does not increase available capital or guarantee more trades. Live entries also require a validated champion, current account evidence and the independent supervisor.</p>
      <form onSubmit={e=>{e.preventDefault();try{run('/automation',{enabled,watchlist:JSON.parse(watchlist)});}catch{setError('Watchlist must be a JSON array.');}}}>
        <label htmlFor="watchlist">Watchlist JSON</label><textarea id="watchlist" rows={6} value={watchlist} onChange={e=>setWatchlist(e.target.value)}/>
        <p className="small muted">Example: [{'{"venue":"UPSTOX","instrument_id":"NSE_EQ|…","timeframe":"15m"}'}]</p>
        <label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/> Enable automatic decisions in {mode}</label>
        <div className="actions section"><button disabled={busy}>Save automation</button><button type="button" disabled={busy} onClick={()=>run('/automation/run-once')}>Run one cycle</button><button type="button" onClick={()=>{const c=worker.configuration as Row;setEnabled(Boolean(c?.enabled));setWatchlist(JSON.stringify(c?.watchlist??[],null,2));}}>Load saved configuration</button></div>
      </form><details className="section"><summary>Available instrument IDs</summary><Records rows={instruments} fields={['venue','instrument_id','source']}/></details></section>
      <section className="card"><h2>Authenticator security</h2><p className="muted">MFA is {mfa.enabled?'enabled':'not enabled'}. Seeds are encrypted on the server using an operator-managed key. Recovery codes are shown once.</p>
        <label htmlFor="operation-password">Owner password</label><input id="operation-password" type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)}/>
        <label htmlFor="operation-otp" className="section">Fresh authenticator code</label><input id="operation-otp" inputMode="numeric" autoComplete="one-time-code" value={otp} onChange={e=>setOtp(e.target.value)} maxLength={6}/>
        {!mfa.enabled && !pending && <button className="section" disabled={busy||!password} onClick={async()=>{setBusy(true);try{setPending(await api('/auth/mfa/begin',{password}));}catch(e){setError(e instanceof Error?e.message:'Setup failed');}finally{setBusy(false);setPassword('');}}}>Set up authenticator</button>}
        {pending && <><div className="notice warn">Add this secret to your authenticator, then confirm a fresh code. Do not share it.</div><pre className="json">{text(pending.secret)}</pre><button disabled={busy||otp.length!==6} onClick={async()=>{setBusy(true);try{const r=await api('/auth/mfa/confirm',{code:otp});onRecovery(r.recovery_codes);}catch(e){setError(e instanceof Error?e.message:'Confirmation failed');}finally{setBusy(false);setOtp('');}}}>Confirm MFA and save recovery codes</button></>}
        <p className="small muted">Each authenticator code is accepted once. Use the next 30-second code for a new sensitive action.</p></section></div>

    <section className="card section"><h2>Actual broker portfolio</h2><div className="notice warn">Live data is separate from virtual accounts. A queued plan is not a fill. Profit is provisional until actual fees and withholding are reconciled. Entry and native stop placement are separate requests; gaps and outages can exceed planned losses.</div>
      <Records rows={rows('accounts')} fields={['venue','available_cash','checked_at','reconciled','reasons']}/>
      <h3 className="section">Supervisor and protection</h3><Records rows={rows('supervisors')} fields={['venue','supervisor_healthy','checked_at','coverage']}/>
      <h3 className="section">Persistent live entry locks</h3><Records rows={rows('locks')} fields={['reason','latched','ts']}/>
      <h3 className="section">Live risk observations</h3><Records rows={rows('risk')} fields={['scope','net_pnl_provisional','drawdown_pct','unresolved_charges','stale_inventory','breaches']}/>
      <h3 className="section">Owned positions</h3><Records rows={rows('positions')} fields={['venue','instrument_id','quantity','cost_basis','realised_pnl','charges_complete']}/>
      <h3 className="section">Execution jobs</h3><Records rows={rows('jobs')} fields={['venue','instrument_id','state','exit_requested','exit_reason']}/>
      <div className="actions section">{rows('jobs').filter(j=>!['CLOSED','ABORTED'].includes(text(j.state))).map(j=><button key={text(j.id)} disabled={busy} onClick={()=>run(`/live/jobs/${j.id}/exit`,{reason:'Owner requested controlled exit'})}>Request exit {text(j.instrument_id)}</button>)}</div>
      <h3 className="section">Actual order states</h3><Records rows={rows('orders')} fields={['venue','instrument_id','purpose','quantity','filled_quantity','state']}/>
      <div className="actions section"><button disabled={busy} onClick={()=>refresh().catch(e=>setError(e.message))}>Refresh actual records</button>{['UPSTOX','COINDCX'].map(v=><button key={v} disabled={busy} onClick={()=>run(`/live/${v}/observe-account`)}>Observe {v} account</button>)}</div>
    </section>

    <section className="card section"><h2>Account readiness review</h2><p className="muted">Record independently checked evidence here. A self-attestation does not establish broker support or prove trading profitability. Sensitive actions use the password and fresh MFA code above.</p>
      <form onSubmit={e=>submit(e,`/live/${venue}/review`,{password,otp,kind,source_url:source,notes})}><div className="formgrid"><div><label>Venue</label><select value={venue} onChange={e=>setVenue(e.target.value)}><option>UPSTOX</option><option>COINDCX</option></select></div><div><label>Evidence category</label><select value={kind} onChange={e=>setKind(e.target.value)}>{evidenceKinds.map(k=><option key={k}>{k}</option>)}</select></div><div className="full"><label>HTTPS evidence source</label><input type="url" required value={source} onChange={e=>setSource(e.target.value)}/><label className="section">Account-specific review notes</label><textarea required minLength={40} value={notes} onChange={e=>setNotes(e.target.value)}/></div></div><button className="section" disabled={busy||!password}>Record review</button></form>
      <div className="actions section"><button disabled={busy||!password} onClick={()=>run(`/configuration/costs/${venue}/verify`,{password,otp,kind:'fee_schedule',source_url:source,notes})}>Attest current fee schedule</button><button disabled={busy||!password} onClick={()=>run(`/live/${venue}/native-stop-contract`,{password,otp,source_url:source,notes,spot_stop_order_type:venue==='COINDCX'?'stop_limit':null,spot_trigger_field:venue==='COINDCX'?'stop_price':null})}>Attest tested native stop contract</button><button disabled={busy||!password} onClick={()=>run(`/live/${venue}/rearm`,{password,otp,reason:notes})}>Review and rearm a flat live account</button></div>
      <form className="section" onSubmit={e=>submit(e,`/live/${venue}/activate`,{password,otp,allocation})}><label htmlFor="live-allocation">Live cash allocation (combined maximum ₹2,000)</label><input id="live-allocation" value={allocation} onChange={e=>setAllocation(e.target.value)}/><button className="section" disabled={busy||!password||!['LIVE','LIVE_CANARY'].includes(mode)}>Activate reviewed venue for 8 hours</button></form>
    </section>
    {result && <section className="card section"><h2>Last operation result</h2><pre className="json">{JSON.stringify(result,null,2)}</pre></section>}
  </>;
}

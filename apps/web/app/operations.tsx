'use client';
import { FormEvent, useEffect, useState } from 'react';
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

  async function refresh() {
    const [l,w,m]=await Promise.all([api('/live/status'),api('/automation/status'),api('/auth/mfa/status')]);
    setLive(l);setWorker(w);setMfa(m);
  }
  useEffect(()=>{ refresh().catch(e=>setError(e.message)); },[api]); // eslint-disable-line react-hooks/exhaustive-deps
  async function run(path:string,body:unknown={}) {
    setBusy(true);setError('');
    try { const r=await api(path,body);setResult(r);await refresh();return r; }
    catch(e) { setError(e instanceof Error?e.message:'Request failed'); }
    finally {setBusy(false);setPassword('');setOtp('');}
  }
  function submit(event:FormEvent,path:string,body:unknown) { event.preventDefault();run(path,body); }
  const rows=(key:string)=>(live[key] as Row[]|undefined)??[];

  return <>
    {error && <div role="alert" className="error">{error}</div>}
    <div className="columns"><section className="card"><h2>Automation watchlist</h2><p className="muted">Select up to 10 permitted instruments. The worker can abstain. Live entries also require a validated champion, current account evidence and the independent supervisor.</p>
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

'use client';
import { FormEvent, useEffect, useRef, useState } from 'react';

type Api = (path: string, body?: unknown) => Promise<any>;
type Readiness = { can_start_live: boolean; blockers: string[]; minimum_live_paper_days: number; minimum_qualifying_fills: number };

export default function ModeControl({ mode, api, onChanged }: { mode: string; api: Api; onChanged: (mode: string) => Promise<void> }) {
  const [target, setTarget] = useState<'PAPER'|'LIVE'|null>(null);
  const [report, setReport] = useState<Readiness|null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [password, setPassword] = useState('');
  const [otp, setOtp] = useState('');
  const [allocation, setAllocation] = useState('2000');
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (target && !dialog.current?.open) { dialog.current?.showModal(); dialog.current?.querySelector<HTMLHeadingElement>('h2')?.focus(); }
    if (!target && dialog.current?.open) dialog.current.close();
  }, [target]);

  async function selectReal() {
    setBusy(true); setError('');
    try { setReport(await api('/execution/mode')); setTarget('LIVE'); }
    catch (error) { setError(error instanceof Error ? error.message : 'Cannot check trading readiness'); }
    finally { setBusy(false); }
  }
  async function change(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    try {
      const result = await api('/execution/mode', {mode:target,venues:['COINDCX'],allocation,password,otp});
      if (result.pending_open_live_positions || result.pending_mode_reconfiguration) setError(result.message + (result.pending_open_live_positions?'. Return to PAPER after positions and pending orders are reconciled.':''));
      else { setTarget(null); await onChanged(result.mode); }
    } catch (error) { setError(error instanceof Error ? error.message : 'Mode change failed'); }
    finally { setPassword(''); setOtp(''); setBusy(false); }
  }
  const live = ['LIVE','LIVE_CANARY'].includes(mode);
  return <>
    <div className="mode-switch" role="group" aria-label="Trading execution mode">
      <button aria-pressed={mode==='PAPER'} disabled={busy} onClick={()=>mode!=='PAPER'?setTarget('PAPER'):undefined}>Paper Trading</button>
      <button aria-pressed={live} disabled={busy} onClick={selectReal}>Real Trading</button>
    </div>
    {!target && error && <span role="alert" className="small negative">{error}</span>}
    <dialog ref={dialog} className="mode-dialog" aria-labelledby="mode-dialog-title" onCancel={()=>{setTarget(null);setPassword('');setOtp('');}} onClose={()=>setTarget(null)}>
      <form onSubmit={change}>
        <h2 id="mode-dialog-title" tabIndex={-1}>{target==='LIVE'?'Real trading readiness':'Switch to paper trading'}</h2>
        {target==='LIVE' && <>
          <p>This controls CoinDCX execution. Real orders use your broker funds. Paper profits do not establish future returns.</p>
          {report && !report.can_start_live ? <div role="alert" className="notice warn"><strong>Real trading is blocked.</strong><ul>{report.blockers.map(reason=><li key={reason}>{reason.replaceAll('_',' ')}</li>)}</ul></div> : <p>Readiness checks passed. Authorize the live session below.</p>}
          <p className="small muted">Current strategy acceptance requires at least {report?.minimum_live_paper_days??60} days and {report?.minimum_qualifying_fills??200} qualifying market-data paper fills, plus economic validation. Two or three days alone do not meet this gate.</p>
          <label htmlFor="mode-capital">Total capital allocation, INR (maximum 2,000)</label><input id="mode-capital" type="number" min="1" max="2000" step="0.01" value={allocation} onChange={e=>setAllocation(e.target.value)} required/>
          <label htmlFor="mode-password" className="section">Owner password</label><input id="mode-password" type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)} disabled={!report?.can_start_live} required/>
          <label htmlFor="mode-otp" className="section">Fresh authenticator code</label><input id="mode-otp" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={otp} onChange={e=>setOtp(e.target.value)} disabled={!report?.can_start_live} required/>
        </>}
        {target==='PAPER' && <p>New live entries will be paused. Existing live positions keep their protection; switching execution mode requires a flat, reconciled account.</p>}
        {error && <div role="alert" className="error">{error}</div>}
        <div className="actions section"><button type="button" disabled={busy} onClick={()=>{setTarget(null);setPassword('');setOtp('');}}>Close</button><button type="submit" className="primary" disabled={busy||(target==='LIVE'&&(!report?.can_start_live||!password||otp.length!==6))}>{busy?'Checking…':target==='LIVE'?'Authorize real trading':'Pause live entries and select PAPER'}</button></div>
      </form>
    </dialog>
  </>;
}

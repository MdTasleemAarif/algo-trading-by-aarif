'use client';
import { FormEvent, useEffect, useState } from 'react';
type Api=(path:string,body?:unknown)=>Promise<any>;
const fields=[
  ['risk_per_trade_pct','Planned risk per trade (%)','0.01','0.50','0.01'],
  ['daily_loss_pct','Maximum daily loss (%)','0.1','1','0.1'],
  ['monthly_loss_pct','Maximum calendar-month loss (%)','0.1','5','0.1'],
  ['max_trades_per_day','Maximum trades per day','1','10','1'],
  ['signal_probability_threshold','Minimum model probability','0.60','0.99','0.01'],
  ['minimum_price_reward_risk','Minimum price reward/risk (before costs)','1.5','20','0.1'],
  ['minimum_cash_reserve_pct','Minimum cash reserve (%)','50','99','1'],
];
export default function RiskSettings({policy,api,onSaved}:{policy:Record<string,unknown>;api:Api;onSaved:()=>Promise<void>}) {
  const [values,setValues]=useState<Record<string,string>>({});
  const [dirty,setDirty]=useState(false);
  const [password,setPassword]=useState('');const [otp,setOtp]=useState('');
  const [busy,setBusy]=useState(false);const [message,setMessage]=useState('');
  useEffect(()=>{if(!dirty)setValues(Object.fromEntries(fields.map(([key])=>[key,String(policy[key]??'')])));},[policy,dirty]);
  async function save(event:FormEvent){
    event.preventDefault();setBusy(true);setMessage('');
    const changes=Object.fromEntries(fields.map(([key])=>[key,key==='max_trades_per_day'?Number(values[key]):values[key]]));
    try{await api('/configuration/risk',{password,otp,changes});await onSaved();setDirty(false);setMessage('Risk settings saved. Live strategies require revalidation after a policy change.');}
    catch(error){setMessage(error instanceof Error?error.message:'Risk settings could not be saved');}
    finally{setBusy(false);setPassword('');setOtp('');}
  }
  return <section className="card section"><h2>Risk settings</h2><p>Capital remains capped at ₹2,000. These settings cannot weaken the server’s hard limits. Changes require flat, reconciled accounts. Stop losses can gap; planned risk is not a guaranteed maximum loss.</p>
    <form onSubmit={save}><div className="formgrid">{fields.map(([key,label,min,max,step])=><div key={key}><label htmlFor={`risk-${key}`}>{label}</label><input id={`risk-${key}`} type="number" min={min} max={max} step={step} required value={values[key]??''} onChange={e=>{setDirty(true);setValues({...values,[key]:e.target.value});}}/></div>)}
      <div><label htmlFor="risk-password">Owner password</label><input id="risk-password" type="password" autoComplete="current-password" required value={password} onChange={e=>setPassword(e.target.value)}/></div>
      <div><label htmlFor="risk-otp">Authenticator code, when enabled</label><input id="risk-otp" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={otp} onChange={e=>setOtp(e.target.value)}/></div>
    </div><button className="section" disabled={busy}>{busy?'Saving…':'Save risk settings'}</button></form>{message&&<p role="status" className="notice">{message}</p>}
  </section>;
}

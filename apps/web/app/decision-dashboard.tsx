'use client';
import { useEffect, useState } from 'react';
type Row = Record<string, any>;
type Api = (path: string, body?: unknown) => Promise<any>;

export default function DecisionDashboard({ api, instruments }: { api: Api; instruments: Row[] }) {
  const [selection,setSelection]=useState('');
  const [timeframe,setTimeframe]=useState('15m');
  const [data,setData]=useState<Row|null>(null);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [version,setVersion]=useState(0);
  useEffect(()=>{if(!selection&&instruments.length)setSelection(`${instruments[0].venue}:${instruments[0].instrument_id}`);},[instruments,selection]);
  useEffect(()=>{
    if(!selection)return;
    let active=true;
    const [venue,...key]=selection.split(':');
    const params=new URLSearchParams({venue,instrument_id:key.join(':'),timeframe});
    let timer: ReturnType<typeof setTimeout>;
    setData(null);
    async function refresh(initial=false) {
      if(!active)return;
      if(!initial&&document.visibilityState==='hidden') { timer=setTimeout(refresh,15000);return; }
      setBusy(true);
      try { const result=await api(`/analysis?${params}`);if(active){setData(result);setError('');} }
      catch(error){if(active){setError(error instanceof Error?error.message:'Analysis unavailable');setData(null);}}
      finally {if(active){setBusy(false);timer=setTimeout(refresh,15000);}}
    }
    refresh(true);
    return()=>{active=false;clearTimeout(timer);};
  },[api,selection,timeframe,version]);
  const format=(value:unknown)=>value==null?'Unavailable':typeof value==='number'?value.toLocaleString('en-IN',{maximumFractionDigits:6}):String(value);
  const facts=(title:string, rows:Row)=> <section className="card"><h2>{title}</h2><div className="checks">{Object.entries(rows).map(([key,value])=><div className="check" key={key}><span>{key.replaceAll('_',' ')}</span><span>{format(value)}</span></div>)}</div></section>;
  const decision=data?.last_automatic_decision;
  const signal=decision?.signal_validation;
  const signalValue=(value:unknown,unit:string)=>value==null?'Unavailable':typeof value==='number'?`${value.toLocaleString('en-IN',{maximumFractionDigits:2})}${unit}`:String(value);
  return <>
    <section className="card"><h2>AI decision evidence</h2><p>Measured market facts and the recorded model decision. Pattern candidates are not trade confirmations; technical readings are not calibrated probabilities.</p>
      <div className="formgrid"><div><label htmlFor="analysis-instrument">Instrument</label><select id="analysis-instrument" value={selection} onChange={e=>setSelection(e.target.value)}>{instruments.map(i=><option key={`${i.venue}:${i.instrument_id}`} value={`${i.venue}:${i.instrument_id}`}>{i.venue} · {i.symbol??i.instrument_id}</option>)}</select></div>
      <div><label htmlFor="analysis-timeframe">Timeframe</label><select id="analysis-timeframe" value={timeframe} onChange={e=>setTimeframe(e.target.value)}>{['1m','3m','5m','15m','30m','1h','4h','1d'].map(t=><option key={t}>{t}</option>)}</select></div></div>
      <button className="section" disabled={busy||!selection} onClick={()=>setVersion(v=>v+1)}>{busy?'Analysing…':'Refresh analysis'}</button>
      <p className="small muted">Updates every 15 seconds while this page is visible. Waiting for a qualifying signal is a normal trading decision.</p>
      {!instruments.length&&<p className="muted">Prepare a paper watchlist or import permitted market history first.</p>}
      {error&&<p role="alert" className="error">{error}</p>}
    </section>
    {data&&<>
      <div className="notice">Sources: {data.sources.join(', ')}. Closed candles: {data.closed_candles}. Cutoff: {new Date(data.data_cutoff).toLocaleString()}. {data.data_quality.stale?'Data is stale; these facts must not authorize new entries.':'Closed-candle freshness passed.'}</div>
      <div className="columns">{facts('Recorded automatic decision',{decision:decision?.decision??decision?.status??'No recorded decision',reason:signal?.summary??decision?.reason??'Not available',last_worker_check:data.decision_at?new Date(data.decision_at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'Unavailable',strategy:decision?.prediction?.family??'Not recorded',model_probability:decision?.prediction?.probability_net_positive!=null?`${(decision.prediction.probability_net_positive*100).toFixed(1)}% (historical calibration; not a guarantee)`:'Unavailable',expected_net_return_pct:decision?.prediction?.expected_net_return_pct??null,uncertainty_rejection:decision?.prediction?.ood??null})}{facts('Trend and regime',data.trend)}</div>
      {data.contextual_analysis&&<section className="card section"><h2>Context strategy evidence</h2>
        <p>Regime: {format(data.contextual_analysis.regime)}. Selected setup: {format(data.contextual_analysis.strategy)}. Higher timeframe: {format(data.contextual_analysis.higher_timeframe?.direction)}.</p>
        <p>{data.contextual_analysis.entry_confirmed?'Technical context confirmed; model validation and order risk approval remain required.':`No confirmed entry: ${(data.contextual_analysis.blockers??[]).join(', ')}`}</p>
        <p className="small muted">Independent confirmations: {(data.contextual_analysis.independent_confirmations??[]).join(', ')||'None'}. Bullish candle confirmed: {data.contextual_analysis.bullish_candle_confirmed?'Yes':'No'}.</p>
        <p className="small muted">ATR plan at the last closed price: {data.contextual_plan?.blocked?data.contextual_plan.blocked:`stop ${format(data.contextual_plan?.stop_price)}, target ${format(data.contextual_plan?.target_price)}`}. This is analysis; the recorded order shows any executable plan.</p>
        {decision?.historical_validation&&<p>Historical validation: {decision.historical_validation.state}. {(decision.historical_validation.blockers??[]).join(', ')}</p>}
      </section>}
      {signal&&<section className="card section"><h2>Signal eligibility checks</h2><p role="status">{signal.summary}</p><div className="tablewrap"><table><thead><tr><th>Check</th><th>Observed</th><th>Required</th><th>Result</th></tr></thead><tbody>{signal.checks.map((check:Row)=><tr key={check.code}><td>{check.label}</td><td>{signalValue(check.observed,check.unit)}</td><td>{check.comparison==='>='?'At least ':''}{signalValue(check.required,check.unit)}</td><td>{check.passed?'Passed':'Not met'}</td></tr>)}</tbody></table></div><p className="small muted">Estimates use historical calibration. Net return includes the model’s training cost assumption{decision?.prediction?.cost_assumption_pct!=null?` (${signalValue(decision.prediction.cost_assumption_pct,'%')})`:''}; actual execution costs may differ. Passing these checks does not bypass order risk checks.</p></section>}
      <div className="columns">{facts('Technical indicators',Object.fromEntries(Object.entries(data.indicators).filter(([,v])=>typeof v!=='object'||v==null)))}{facts('Volume and provenance',{relative_volume:data.volume.relative_volume20,obv:data.volume.obv,session_vwap:data.volume.session_vwap,anchored_vwap:data.volume.anchored_vwap,anchor:data.volume.anchor,estimated_buy_pressure:data.volume.estimated_buy_pressure,volume_delta:data.volume.volume_delta,cvd:data.volume.cvd})}</div>
      <p className="notice warn">{data.volume.pressure_provenance}. {data.volume.unavailable_reason}.</p>
      <div className="columns">{facts('Price structure',data.structure)}{facts('Recorded paper order',data.last_paper_order??{state:'No paper order planned or recorded'})}</div>
      <section className="card section"><h2>Patterns and potential traps</h2><p>{[...data.candlestick_patterns,...data.chart_pattern_candidates].map((p:Row)=>`${p.name.replaceAll('_',' ')} (${p.status})`).join(' · ')||'No qualifying pattern candidate detected.'}</p><p>{data.trap_signals.join(' · ')||'No configured trap signal detected.'}</p><p className="small muted">These are rule-based detection signals, not proof of manipulation or future price direction.</p></section>
      <section className="card section"><h2>Timeframe alignment</h2><p>{data.timeframe_conflict?'Higher and lower timeframe trends conflict.':'No observed directional conflict across available timeframes.'}</p><div className="tablewrap"><table><thead><tr><th>Timeframe</th><th>Availability</th><th>Trend</th><th>Derived</th></tr></thead><tbody>{data.timeframe_alignment.map((r:Row)=><tr key={r.timeframe}><td>{r.timeframe}</td><td>{r.status.replaceAll('_',' ')}</td><td>{r.direction??'Unavailable'}</td><td>{r.derived?'From complete source candles':'No'}</td></tr>)}</tbody></table></div></section>
      <details className="card section"><summary>Definitions, levels and limitations</summary><pre className="json">{JSON.stringify({levels:data.levels,definitions:data.definitions,limitations:data.limitations},null,2)}</pre></details>
    </>}
  </>;
}

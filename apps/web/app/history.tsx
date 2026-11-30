'use client';

import { FormEvent, useCallback, useEffect, useState } from 'react';

type Row = Record<string, unknown>;
type Trade = Row & { id: string; venue: string; instrument_id: string; status: string; orders: Row[]; fills: Row[] };
type History = { total: number; offset: number; limit: number; has_more: boolean; summary: Row; daily: Row[]; monthly: Row[]; items: Trade[]; notes: string[] };
type Api = (path: string, body?: unknown) => Promise<any>;
const text = (value: unknown) => value == null ? '—' : String(value);
const money = (value: unknown) => value == null ? 'Pending' : new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(Number(value));
const at = (value: unknown) => value == null ? '—' : new Date(String(value)).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' });

function Records({ rows, fields }: { rows: Row[]; fields: string[] }) {
  return <div className="tablewrap"><table><thead><tr>{fields.map(field => <th key={field}>{field.replaceAll('_', ' ')}</th>)}</tr></thead><tbody>{rows.map((row, index) => <tr key={text(row.id ?? index)}>{fields.map(field => <td key={field}>{text(row[field])}</td>)}</tr>)}</tbody></table>{rows.length === 0 && <p className="muted">No recorded activity.</p>}</div>;
}

export default function TradingHistory({ api }: { api: Api }) {
  const [venue, setVenue] = useState('');
  const [fromDate, setFromDate] = useState('');
  const [toDate, setToDate] = useState('');
  const [filters, setFilters] = useState('');
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<History | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setBusy(true);
    setError('');
    try { setResult(await api(`/live/history?${filters}&limit=50&offset=${offset}`)); }
    catch (problem) { setError(problem instanceof Error ? problem.message : 'History request failed'); }
    finally { setBusy(false); }
  }, [api, filters, offset]);

  useEffect(() => { refresh(); }, [refresh]);

  function applyFilters(event: FormEvent) {
    event.preventDefault();
    const query = new URLSearchParams();
    if (venue) query.set('venue', venue);
    if (fromDate) query.set('from_date', fromDate);
    if (toDate) query.set('to_date', toDate);
    setOffset(0);
    setFilters(query.toString());
    setSelected(null);
  }

  const detail = result?.items.find(trade => trade.id === selected);
  const summary = result?.summary ?? {};
  return <>
    {error && <div className="error" role="alert">{error}</div>}
    <section className="card">
      <h2>Real trading history</h2>
      <p className="muted">Actual bot trades appear here after broker executions are recorded. Each trade groups its entry, partial fills and exits. Dates use India time.</p>
      <form onSubmit={applyFilters}><div className="formgrid">
        <div><label htmlFor="history-venue">History venue</label><select id="history-venue" value={venue} onChange={event => setVenue(event.target.value)}><option value="">All venues</option><option>UPSTOX</option><option>COINDCX</option></select></div>
        <div><label htmlFor="history-from">History from</label><input id="history-from" type="date" value={fromDate} onChange={event => setFromDate(event.target.value)}/></div>
        <div><label htmlFor="history-to">History to</label><input id="history-to" type="date" value={toDate} onChange={event => setToDate(event.target.value)}/></div>
      </div><div className="actions section"><button disabled={busy}>Apply history filters</button><button type="button" disabled={busy} onClick={refresh}>Refresh history</button><a href={`/api/live/history.csv?${filters}&offset=${offset}`}>Download CSV (up to 500 trades from this page)</a></div></form>
    </section>
    {result && <>
      <div className="stats section">{[
        ['Trades entered', text(summary.trades_entered)], ['Completed trades', text(summary.trades_closed)], ['Open trades', text(summary.trades_open)],
        ['Closed P&L · known charges', money(summary.closed_net_pnl_provisional)], ['Closed P&L · reconciled trades', money(summary.closed_net_pnl_reconciled)],
        ['Win rate · reconciled trades', summary.win_rate_pct == null ? '—' : `${summary.win_rate_pct}%`],
      ].map(([label, value]) => <div className="stat" key={label}><div className="eyebrow">{label}</div><div className="number">{value}</div></div>)}</div>
      <section className="card section">
        <p className="small muted">Wins: {text(summary.winning_trades)} · Losses: {text(summary.losing_trades)} · Breakeven: {text(summary.breakeven_trades)} · Completed trades awaiting charges: {text(summary.provisional_closed_trades)}</p>
        {result.items.length === 0 ? <div className="empty">No real trades recorded for these filters. PAPER trades appear in their own views.</div> : <div className="tablewrap"><table><thead><tr>{['Venue / instrument', 'Status', 'Entry (IST)', 'Exit (IST)', 'Entry / exit qty', 'Entry / exit price', 'Gross P&L', 'Fees', 'Net P&L', 'Charges', 'Details'].map(label => <th key={label}>{label}</th>)}</tr></thead><tbody>{result.items.map(trade => <tr key={trade.id}>
          <td>{trade.venue}<br/>{trade.instrument_id}</td><td>{trade.status}</td><td>{at(trade.entry_at)}</td><td>{at(trade.exit_at)}</td>
          <td>{text(trade.entry_quantity)} / {text(trade.exit_quantity)}</td><td>{money(trade.average_entry)} / {money(trade.average_exit)}</td>
          <td>{money(trade.gross_pnl)}</td><td>{money(trade.fees_inr)}</td><td>{money(trade.net_pnl ?? trade.realised_pnl_provisional)}{trade.net_pnl == null && <span className="small muted"> · provisional realised</span>}</td><td>{text(trade.charges_status)}</td>
          <td><button onClick={() => setSelected(selected === trade.id ? null : trade.id)}>{selected === trade.id ? 'Hide' : 'View'}</button></td>
        </tr>)}</tbody></table></div>}
        <div className="actions section"><button disabled={busy || offset === 0} onClick={() => { setOffset(Math.max(0, offset - 50)); setSelected(null); }}>Previous</button><span>{result.total === 0 ? '0' : `${offset + 1}–${Math.min(offset + result.limit, result.total)}`} of {result.total}</span><button disabled={busy || !result.has_more} onClick={() => { setOffset(offset + 50); setSelected(null); }}>Next</button></div>
      </section>
      {detail && <section className="card section"><h2>Trade details</h2><p>{detail.venue} · {detail.instrument_id} · {detail.id}</p><p>Exit reason: {text(detail.exit_reason)} · Remaining quantity: {text(detail.remaining_quantity)} · Recorded TDS credit: {money(detail.tds_credit_inr)}</p><h3>Broker orders</h3><Records rows={detail.orders} fields={['venue_order_id', 'purpose', 'side', 'quantity', 'filled_quantity', 'state']}/><h3 className="section">Actual fills</h3><Records rows={detail.fills} fields={['id', 'side', 'ts', 'quantity', 'price', 'fee_amount', 'fee_asset', 'tds_amount']}/></section>}
      <div className="columns section"><section className="card"><h2>Daily closed trades</h2><Records rows={result.daily} fields={['period', 'trades', 'net_pnl_provisional']}/></section><section className="card"><h2>Monthly closed trades</h2><Records rows={result.monthly} fields={['period', 'trades', 'net_pnl_provisional']}/></section></div>
      <div className="notice section">{result.notes.map(note => <p key={note}>{note}</p>)}</div>
    </>}
  </>;
}

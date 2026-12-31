import { useEffect, useState } from "react";
import { api } from "./api";

type Run = {
  bill_run_id: number; period_start: string; period_end: string; created_at: string; bills: number; corrections: number;
  amount_due: string; held: { reason: string; accounts: number }[];
};
type Row = { bill_id: number; account_id: string; meter_id: string; rate_class: string; kwh: string; replaces: number | null; total: string; amount_due: string };
type Line = { group: string; label: string; quantity: string; unit: string; rate: string; amount: string; from?: string; to?: string };
type Net = { sent_kwh: string; lines: Line[]; earned: string; opening: string; applied: string; balance: string; expired?: string };
export type Bill = {
  bill_id: number; account_id: string; period_start: string; period_end: string; replaces: number | null; replaced_by: number | null;
  total: string; amount_due: string; final: boolean;
  detail: { cancelled?: boolean; meter_id: string; rate_class: string; plan: string; kwh: string; kw: string; lines: Line[]; subtotal: string; hst: string; rebate: string; rates: [string, string][]; net_metering?: Net };
};

export const CLASSES: Record<string, string> = { residential: "Residential", gs_lt_50: "Small business", gs_50_4999: "Business, 50 kW or more" };
export const PLANS: Record<string, string> = { tou: "Time-of-use", tiered: "Tiered", ulo: "Ultra-low overnight", market: "Market price" };
const GROUPS = [["electricity", "Electricity"], ["delivery", "Delivery"], ["regulatory", "Regulatory charges"]];
export const money = (v: string | number) => Number(v).toLocaleString("en-CA", { style: "currency", currency: "CAD" });
const amount = (v: string) => Number(v).toLocaleString("en-CA", { maximumFractionDigits: 3 });
const count = (n: number, one: string) => `${n.toLocaleString("en-CA")} ${one}${n === 1 ? "" : "s"}`;

type NoAccount = { meters: number; kwh: string; items: { meter_id: string; first: string; last: string; kwh: string; days_without_reads: number; previous_account: string | null }[] };

function NoAccountView({ data, run }: { data: NoAccount; run: Run }) {
  const days = (g: NoAccount["items"][number]) => (g.first === g.last ? g.first : `${g.first} to ${g.last}`);
  return (
    <article className="review">
      <header>
        <h2>Power used with no account</h2>
        <p>{run.period_start} to {run.period_end}. Nobody is billed for these days until an account covers them.</p>
      </header>
      <div className="table tall charges">
        <table>
          <thead><tr><th>Meter</th><th className="wide">Days without an account</th><th className="wide">Previous account</th><th className="n">Energy used</th></tr></thead>
          <tbody>
            {data.items.map((g) => (
              <tr key={g.meter_id + g.first}>
                <td>
                  {g.meter_id}
                  <span className="muted dates narrow">{days(g)}</span>
                  <span className="muted dates narrow">Previous account: {g.previous_account ?? "none"}</span>
                  {g.days_without_reads > 0 && <span className="muted dates">{count(g.days_without_reads, "day")} without a usable read</span>}
                </td>
                <td className="wide">{days(g)}</td><td className="wide">{g.previous_account ?? "None"}</td><td className="n">{amount(g.kwh)} kWh</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.items.length === 200 && <p className="muted">Showing the 200 largest. For the full list, run: python -m openmdm no-account {run.period_start} {run.period_end}</p>}
    </article>
  );
}

function LineRow({ line: l }: { line: Line }) {
  const quantity = l.unit === "$" ? money(l.quantity) : `${amount(l.quantity)} ${l.unit}`;
  return (
    <tr>
      <td>
        {l.label}
        {l.from && <span className="muted dates">{l.from} to {l.to}</span>}
        <span className="muted dates narrow">{quantity} at {l.rate}</span>
      </td>
      <td className="n wide">{quantity}</td><td className="n wide">{l.rate}</td><td className="n">{money(l.amount)}</td>
    </tr>
  );
}

function NetMetering({ net }: { net: Net }) {
  return (
    <>
      <h3>How the net metering credit was worked out</h3>
      <div className="table tall charges">
        <table>
          <thead><tr><th>Power sent to the grid</th><th className="n wide">Quantity</th><th className="n wide">Rate</th><th className="n">Value</th></tr></thead>
          <tbody>{net.lines.map((l, i) => <LineRow key={i} line={l} />)}</tbody>
          <tbody>
            <tr className="group"><th colSpan={3}>Earned this period</th><th className="n">{money(net.earned)}</th></tr>
            <tr><td colSpan={3}>Carried in from the last bill</td><td className="n">{money(net.opening)}</td></tr>
            <tr><td colSpan={3}>Used on this bill</td><td className="n">{money(-Number(net.applied))}</td></tr>
            {net.expired && <tr><td colSpan={3}>Expired</td><td className="n">{money(-Number(net.expired))}</td></tr>}
            <tr className="group"><th colSpan={3}>Carried to the next bill</th><th className="n">{money(net.balance)}</th></tr>
          </tbody>
        </table>
      </div>
    </>
  );
}

export function BillView({ bill, onOpen }: { bill: Bill; onOpen: (id: number) => void }) {
  const d = bill.detail;
  return (
    <article className="review">
      <header>
        <h2>{bill.account_id}</h2>
        <p>{bill.period_start} to {bill.period_end}. {CLASSES[d.rate_class] ?? d.rate_class}, {PLANS[d.plan]}. Meter {d.meter_id}.</p>
      </header>
      {bill.final && !d.cancelled && <p className="note">Final bill. The account closed on {bill.period_end}.</p>}
      {d.cancelled && <p className="note">Cancelled. The account wasn't open during this period.</p>}
      {bill.replaced_by && <p className="note">This bill was corrected. <button onClick={() => onOpen(bill.replaced_by!)}>Open the correction</button></p>}
      {bill.replaces && <p className="note">This corrects an earlier bill. <button onClick={() => onOpen(bill.replaces!)}>Open the earlier bill</button></p>}
      <dl className="facts">
        <div><dt>{bill.replaces ? "Corrected total" : "Total"}</dt><dd>{money(bill.total)}</dd></div>
        {bill.replaces && <div><dt>{Number(bill.amount_due) < 0 ? "Credit to customer" : "Extra to pay"}</dt><dd>{money(Math.abs(Number(bill.amount_due)))}</dd></div>}
        <div><dt>Energy used</dt><dd>{amount(d.kwh)} kWh</dd></div>
        {d.net_metering && <div><dt>Sent to the grid</dt><dd>{amount(d.net_metering.sent_kwh)} kWh</dd></div>}
        <div><dt>Highest demand</dt><dd>{amount(d.kw)} kW</dd></div>
      </dl>
      {!d.cancelled && <div className="table tall charges">
        <table>
          <thead><tr><th>Charge</th><th className="n wide">Quantity</th><th className="n wide">Rate</th><th className="n">Amount</th></tr></thead>
          {GROUPS.map(([key, name]) => {
            const lines = d.lines.filter((l) => l.group === key);
            if (!lines.length) return null;
            return (
              <tbody key={key}>
                <tr className="group"><th colSpan={3} scope="rowgroup">{name}</th><th className="n">{money(lines.reduce((t, l) => t + Math.round(Number(l.amount) * 100), 0) / 100)}</th></tr>
                {lines.map((l, i) => <LineRow key={i} line={l} />)}
              </tbody>
            );
          })}
          <tbody>
            {d.net_metering && <tr className="group"><th colSpan={3}>Net metering credit</th><th className="n">{money(-Number(d.net_metering.applied))}</th></tr>}
            <tr className="group"><th colSpan={3}>Subtotal</th><th className="n">{money(d.subtotal)}</th></tr>
            <tr><td colSpan={3}>HST</td><td className="n">{money(d.hst)}</td></tr>
            {Number(d.rebate) !== 0 && <tr><td colSpan={3}>Ontario Electricity Rebate</td><td className="n">{money(d.rebate)}</td></tr>}
            <tr className="group"><th colSpan={3}>Total</th><th className="n">{money(bill.total)}</th></tr>
          </tbody>
        </table>
      </div>}
      {d.net_metering && <NetMetering net={d.net_metering} />}
      {!d.cancelled && <p className="muted">Rates used: {d.rates.map(([code, from]) => `${code} from ${from}`).join(", ")}.</p>}
    </article>
  );
}

export function Bills({ onError }: { onError: (e: unknown) => void }) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [bill, setBill] = useState<Bill | null>(null);
  const [gaps, setGaps] = useState<NoAccount | null>(null);
  const [showGaps, setShowGaps] = useState(false);

  useEffect(() => {
    api<Run[]>("/bill-runs").then((r) => { setRuns(r); setRun(r.find((x) => x.bills > 0) ?? r[0] ?? null); }).catch(onError);
  }, [onError]);
  useEffect(() => {
    setGaps(null);
    setShowGaps(false);
    if (!run) return;
    let current = true;
    api<NoAccount>(`/bill-runs/${run.bill_run_id}/no-account`).then((g) => current && setGaps(g)).catch(onError);
    return () => { current = false; };
  }, [run, onError]);
  useEffect(() => {
    if (!run) return;
    let current = true;
    const wait = setTimeout(() => {
      api<Row[]>(`/bill-runs/${run.bill_run_id}/bills?q=${encodeURIComponent(search.trim())}`)
        .then((r) => { if (current) { setRows(r); setOpen(r[0]?.bill_id ?? null); } }).catch(onError);
    }, 200);
    return () => { current = false; clearTimeout(wait); };
  }, [run, search, onError]);
  useEffect(() => {
    let current = true;
    if (open === null) setBill(null);
    else api<Bill>(`/bills/${open}`).then((b) => current && setBill(b)).catch(onError);
    return () => { current = false; };
  }, [open, onError]);

  if (!runs) return <main />;
  if (!run) return <main className="single"><p className="empty">No billing runs yet. Start one with: python -m openmdm bill START END</p></main>;
  return (
    <main>
      <nav aria-label="Bills">
        <div className="filters one">
          <select aria-label="Billing run" value={run.bill_run_id} onChange={(e) => setRun(runs.find((r) => r.bill_run_id === Number(e.target.value))!)}>
            {runs.map((r) => <option key={r.bill_run_id} value={r.bill_run_id}>Run {r.bill_run_id}: {r.period_start} to {r.period_end}</option>)}
          </select>
          <input type="search" aria-label="Find an account or meter" placeholder="Account or meter number" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <div className="summary">
          <b>{count(run.bills, "bill")}, {money(run.amount_due)}</b>
          {run.corrections > 0 && <span>{count(run.corrections, "correction")}</span>}
          {run.held.map((h) => <span key={h.reason} className="muted">{count(h.accounts, "account")} held. {h.reason}</span>)}
          {gaps && gaps.meters > 0 && <button aria-pressed={showGaps} onClick={() => setShowGaps(!showGaps)}>{count(gaps.meters, "meter")} with no account used {amount(gaps.kwh)} kWh</button>}
        </div>
        <ul>
          {rows.map((r) => (
            <li key={r.bill_id}>
              <button aria-current={!showGaps && open === r.bill_id} onClick={() => { setOpen(r.bill_id); setShowGaps(false); }}>
                <span><b>{r.account_id}</b><span>{money(r.total)}</span></span>
                <span className="muted">{r.meter_id}, {amount(r.kwh)} kWh{r.replaces ? ", correction" : ""}</span>
              </button>
            </li>
          ))}
          {rows.length === 100 && <li className="more muted">Showing the first 100. Search to find others.</li>}
        </ul>
      </nav>
      <section>{showGaps && gaps ? <NoAccountView data={gaps} run={run} /> : bill ? <BillView bill={bill} onOpen={setOpen} /> : <p className="empty">No bills to show.</p>}</section>
    </main>
  );
}

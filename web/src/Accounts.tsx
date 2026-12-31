import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { type Bill, BillView, CLASSES, money, PLANS } from "./Bills";

type Span = { account_id: string; active_from: string; active_to: string | null };
type Row = Span & { meter_id: string };
type Change = { change_id: number; field: "rate_class" | "plan" | "net_metering"; value: string; received_on: string; starts_on: string };
type Account = Row & {
  rate_class: string; plan: string; net_metering: string; changes: Change[]; on_meter: Span[]; out_of_date: { first: string; last: string }[];
  bills: { bill_id: number; period_start: string; period_end: string; total: string; cancelled: boolean }[];
  log: { at: string; author: string; entry: string }[];
};
type Form = "move" | "plan" | "class" | "net" | "open" | null;

const localDay = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const today = () => localDay(new Date());
const dayAfter = (day: string) => { const d = new Date(`${day}T12:00`); d.setDate(d.getDate() + 1); return localDay(d); };
const isDay = (day: string) => /^\d{4}-\d\d-\d\d$/.test(day);
const describe = (c: Change) =>
  c.field === "plan" ? `Price plan: ${PLANS[c.value] ?? c.value}` : c.field === "rate_class" ? `Rate class: ${CLASSES[c.value] ?? c.value}` : c.value === "true" ? "Net metering starts" : "Net metering ends";
const openDays = (a: Span) => (a.active_to ? `${a.active_from} to ${a.active_to}` : `Since ${a.active_from}`);

function Options({ of, except }: { of: Record<string, string>; except?: string }) {
  return <>{Object.entries(of).filter(([k]) => k !== except).map(([k, name]) => <option key={k} value={k}>{name}</option>)}</>;
}

function NewCustomer({ firstDay, account }: { firstDay: string; account: Account }) {
  const [rateClass, setRateClass] = useState(account.rate_class);
  return (
    <>
      <label>New account number<input name="account" required maxLength={50} autoComplete="off" /></label>
      <label>First day<input key={firstDay} name="first_day" type="date" required defaultValue={firstDay} /></label>
      <label>Rate class<select name="rate_class" value={rateClass} onChange={(e) => setRateClass(e.target.value)}><Options of={CLASSES} /></select></label>
      <label>Price plan<select key={rateClass} name="plan" defaultValue={rateClass === "gs_50_4999" ? "market" : "tou"}><Options of={PLANS} /></select></label>
      <label className="check"><input name="net_metering" type="checkbox" /> Has a net metering agreement</label>
    </>
  );
}

const newCustomer = (f: FormData) => ({
  account: f.get("account"), rate_class: f.get("rate_class"), plan: f.get("plan"), first_day: f.get("first_day"), net_metering: f.get("net_metering") === "on",
});

function AccountForm({ kind, account, onSave, onCancel }: {
  kind: Exclude<Form, null>; account: Account; onSave: (path: string, body: unknown, open?: string) => Promise<void>; onCancel: () => void;
}) {
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [lastDay, setLastDay] = useState(account.active_to ?? today());
  const [someoneNew, setSomeoneNew] = useState(!account.active_to);
  const [received, setReceived] = useState(today());
  const [suggested, setSuggested] = useState("");
  const [rateClass, setRateClass] = useState(account.rate_class);
  const here = `/accounts/${encodeURIComponent(account.account_id)}`;

  useEffect(() => {
    if (kind !== "plan" || !isDay(received)) return;
    let current = true;
    api<{ starts: string }>(`/plan-start/${received}`).then((r) => current && setSuggested(r.starts)).catch(() => {});
    return () => { current = false; };
  }, [kind, received]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const f = new FormData(event.currentTarget);
    setSaving(true);
    setError("");
    try {
      const dates = { received: f.get("received"), starts: f.get("starts") };
      if (kind === "move") await onSave(`${here}/move`, { last_day: lastDay, new: someoneNew ? newCustomer(f) : null });
      else if (kind === "open") await onSave("/accounts", { ...newCustomer(f), meter: account.meter_id }, String(f.get("account")));
      else if (kind === "plan") await onSave(`${here}/changes`, { ...dates, plan: f.get("plan") });
      else if (kind === "class") await onSave(`${here}/changes`, { ...dates, plan: f.get("plan"), rate_class: rateClass });
      else await onSave(`${here}/changes`, { ...dates, net_metering: account.net_metering !== "true" });
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  }

  const notice = <label>Notice date<input name="received" type="date" required value={received} onChange={(e) => setReceived(e.target.value)} /></label>;
  const starts = (hint: string) => (
    <label>For billing periods starting on or after<input key={suggested} name="starts" type="date" required min={received} defaultValue={suggested} /><small>{hint}</small></label>
  );
  const parts: Record<Exclude<Form, null>, [string, ReactNode]> = {
    move: [account.active_to ? "Change the closing date" : "Record a move", <>
      <label>Last day for {account.account_id}<input type="date" required min={account.active_from} value={lastDay} onChange={(e) => setLastDay(e.target.value)} /></label>
      {!account.active_to && <label className="check"><input type="checkbox" checked={someoneNew} onChange={(e) => setSomeoneNew(e.target.checked)} /> Someone new is taking over this meter</label>}
      {someoneNew && <NewCustomer account={account} firstDay={isDay(lastDay) ? dayAfter(lastDay) : ""} />}
    </>],
    open: [`Open a new account on ${account.meter_id}`, <NewCustomer account={account} firstDay={account.active_to ? dayAfter(account.active_to) : today()} />],
    plan: ["Change price plan", <>
      <label>New plan<select name="plan"><Options of={Object.fromEntries(Object.entries(PLANS).filter(([k]) => k !== "market"))} except={account.plan} /></select></label>
      {notice}{starts("Filled in with ten business days from the notice. Choose an earlier date if you can make the switch sooner.")}
    </>],
    class: ["Change rate class", <>
      <label>New rate class<select value={rateClass} onChange={(e) => setRateClass(e.target.value)}><Options of={CLASSES} /></select></label>
      <label>Price plan<select key={rateClass} name="plan" defaultValue={rateClass === account.rate_class ? account.plan : rateClass === "gs_50_4999" ? "market" : "tou"}><Options of={PLANS} /></select></label>
      {notice}{starts("If the utility started this change, give written notice at least one billing cycle ahead.")}
    </>],
    net: [account.net_metering === "true" ? "End net metering" : "Start net metering", <>
      {notice}{starts("Use the first day of the billing period the agreement starts or ends in.")}
    </>],
  };
  return (
    <form className="panel" onSubmit={submit}>
      <h3>{parts[kind][0]}</h3>
      <div className="fields">{parts[kind][1]}</div>
      {error && <p className="note" role="alert">{error}</p>}
      <div className="row"><button className="primary" disabled={saving}>Save</button><button type="button" onClick={onCancel}>Cancel</button></div>
    </form>
  );
}

function AccountView({ account: a, onSaved, onOpen, onError }: {
  account: Account; onSaved: (a: Account) => void; onOpen: (id: string) => void; onError: (e: unknown) => void;
}) {
  const [form, setForm] = useState<Form>(null);
  const [bill, setBill] = useState<Bill | null>(null);
  const here = `/accounts/${encodeURIComponent(a.account_id)}`;
  const showBill = (id: number) => api<Bill>(`/bills/${id}`).then(setBill).catch(onError);
  async function save(path: string, body: unknown, open?: string) {
    const saved = await api<Account>(path, "POST", body);
    setForm(null);
    if (open) onOpen(saved.account_id);
    else onSaved(saved);
  }
  if (bill) return <><p className="back"><button onClick={() => setBill(null)}>Back to {a.account_id}</button></p><BillView bill={bill} onOpen={showBill} /></>;
  const vacant = a.active_to && a.on_meter[0].account_id === a.account_id;
  return (
    <article className="review">
      <header>
        <h2>{a.account_id}</h2>
        <p>Meter {a.meter_id}. {a.active_to ? `Open ${openDays(a)}.` : `Open since ${a.active_from}.`}</p>
      </header>
      {a.out_of_date.length > 0 && (
        <div className="note">
          <p>Bills on this meter are out of date. To correct them, run:</p>
          {a.out_of_date.map((p) => <p key={p.first + p.last}><code>python -m openmdm bill {p.first} {p.last}</code></p>)}
        </div>
      )}
      <dl className="facts">
        <div><dt>Rate class</dt><dd>{CLASSES[a.rate_class] ?? a.rate_class}</dd></div>
        <div><dt>Price plan</dt><dd>{PLANS[a.plan] ?? a.plan}</dd></div>
        <div><dt>Net metering</dt><dd>{a.net_metering === "true" ? "Yes" : "No"}</dd></div>
      </dl>
      {form ? <AccountForm key={form} kind={form} account={a} onSave={save} onCancel={() => setForm(null)} /> : (
        <div className="row">
          {!a.active_to && <button onClick={() => setForm("move")}>Record a move</button>}
          {vacant && <button onClick={() => setForm("open")}>Open a new account</button>}
          {a.active_to && <button onClick={() => setForm("move")}>Change the closing date</button>}
          {vacant && <button onClick={() => save(`${here}/close`, { last_day: null }).catch(onError)}>Reopen</button>}
          {a.plan !== "market" && <button onClick={() => setForm("plan")}>Change price plan</button>}
          <button onClick={() => setForm("class")}>Change rate class</button>
          <button onClick={() => setForm("net")}>{a.net_metering === "true" ? "End net metering" : "Start net metering"}</button>
        </div>
      )}
      {a.changes.length > 0 && (
        <div className="table tall charges">
          <table>
            <thead><tr><th>Change</th><th className="wide">For billing periods from</th><th className="wide">Notice date</th><th /></tr></thead>
            <tbody>
              {a.changes.map((c) => (
                <tr key={c.change_id}>
                  <td>{describe(c)}<span className="muted dates narrow">From {c.starts_on}. Notice: {c.received_on}</span></td>
                  <td className="wide">{c.starts_on}</td><td className="wide">{c.received_on}</td>
                  <td className="n">{!(c.field === "plan" && a.changes.some((o) => o.field === "rate_class" && o.received_on === c.received_on)) && <button aria-label={`Cancel: ${describe(c)}`} onClick={() => api<Account>(`${here}/changes/${c.change_id}`, "DELETE").then(onSaved).catch(onError)}>Cancel</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {a.on_meter.length > 1 && (
        <div className="table tall">
          <table>
            <thead><tr><th>Accounts on this meter</th><th>Open</th></tr></thead>
            <tbody>{a.on_meter.map((o) => <tr key={o.account_id}><td>{o.account_id === a.account_id ? o.account_id : <button onClick={() => onOpen(o.account_id)}>{o.account_id}</button>}</td><td>{openDays(o)}</td></tr>)}</tbody>
          </table>
        </div>
      )}
      {a.bills.length > 0 && (
        <div className="table tall">
          <table>
            <thead><tr><th>Bill</th><th className="n">Total</th></tr></thead>
            <tbody>{a.bills.map((b) => <tr key={b.bill_id}><td><button onClick={() => showBill(b.bill_id)}>{b.period_start} to {b.period_end}</button></td><td className="n">{b.cancelled ? "Cancelled" : money(b.total)}</td></tr>)}</tbody>
          </table>
        </div>
      )}
      {a.log.length > 0 && (
        <div className="history">
          <h3>History</h3>
          <ul className="history">{a.log.map((l, i) => <li key={i}>{l.entry}<span className="muted dates">{l.author}, {new Date(l.at).toLocaleString("en-CA")}</span></li>)}</ul>
        </div>
      )}
    </article>
  );
}

export function Accounts({ onError }: { onError: (e: unknown) => void }) {
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<Row[] | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [account, setAccount] = useState<Account | null>(null);
  const find = useCallback((q: string) => api<Row[]>(`/accounts?q=${encodeURIComponent(q.trim())}`), []);

  useEffect(() => {
    let current = true;
    const wait = setTimeout(() => { find(search).then((r) => { if (current) { setRows(r); setOpen(r[0]?.account_id ?? null); } }).catch(onError); }, 200);
    return () => { current = false; clearTimeout(wait); };
  }, [search, find, onError]);
  useEffect(() => {
    let current = true;
    setAccount(null);
    if (open) api<Account>(`/accounts/${encodeURIComponent(open)}`).then((a) => current && setAccount(a)).catch(onError);
    return () => { current = false; };
  }, [open, onError]);

  const refresh = () => find(search).then(setRows).catch(onError);
  return (
    <main>
      <nav aria-label="Accounts">
        <div className="filters one">
          <input type="search" aria-label="Find an account or meter" placeholder="Account or meter number" value={search} onChange={(e) => setSearch(e.target.value)} />
        </div>
        <ul>
          {rows?.map((r) => (
            <li key={r.account_id}>
              <button aria-current={open === r.account_id} onClick={() => setOpen(r.account_id)}>
                <span><b>{r.account_id}</b><span className="muted">{r.active_to ? `Closes ${r.active_to}` : ""}</span></span>
                <span className="muted">{r.meter_id}</span>
              </button>
            </li>
          ))}
          {rows?.length === 100 && <li className="more muted">Showing the first 100. Search to find others.</li>}
        </ul>
      </nav>
      <section>
        {account ? <AccountView key={account.account_id} account={account} onSaved={(a) => { setAccount(a); refresh(); }} onOpen={(id) => { setOpen(id); refresh(); }} onError={onError} />
          : rows?.length === 0 && <p className="empty">{search ? "No account or meter starts with that." : "No accounts yet. Load them with: python -m openmdm accounts FILE"}</p>}
      </section>
    </main>
  );
}

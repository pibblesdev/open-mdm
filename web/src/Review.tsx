import { type FormEvent, useMemo, useState } from "react";
import { api, ApiError, channelName, type Read, readPath, reasonHeld, unitName } from "./api";
import { Chart, timeOf } from "./Chart";

const VALID = /^\d{1,9}(\.\d{1,3})?$/;
const show = (v: number | null) => (v === null ? "" : String(v));
const fixed = (v: number) => v.toFixed(3);

/** Fill held intervals with the typical shape, scaled so the day adds up to the register. */
function fromTypical(read: Read, held: boolean[]) {
  const sum = (pick: (i: number) => number) => held.reduce((t, _, i) => t + pick(i), 0);
  const shape = sum((i) => (held[i] ? read.typical![i] : 0));
  const left = read.register_use === null ? null : read.register_use - sum((i) => (held[i] ? 0 : read.values[i] ?? 0));
  const scale = left !== null && left >= 0 && shape > 0 ? left / shape : 1;
  let running = 0, given = 0;
  return read.values.map((v, i) => {
    if (!held[i]) return show(v);
    // Round the running total, not each value, so the parts still add up exactly.
    running += read.typical![i] * scale;
    const next = Math.round(running * 1000), value = next - given;
    given = next;
    return String(value / 1000);
  });
}

export function Review({ read, onSaved, onReload }: { read: Read; onSaved: () => void; onReload: () => void }) {
  const original = useMemo(() => read.values.map(show), [read]);
  const held = useMemo(() => read.status.map((s) => s === "NVE"), [read]);
  const [draft, setDraft] = useState(original);
  const [everything, setEverything] = useState(false);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [saving, setSaving] = useState(false);

  const unit = unitName(read.unit);
  const numbers = draft.map((v) => (v.trim() !== "" && Number.isFinite(Number(v)) ? Number(v) : null));
  const invalid = draft.filter((v) => !VALID.test(v)).length;
  const total = numbers.reduce<number>((t, v) => t + (v ?? 0), 0);
  const difference = read.register_use === null ? null : total - read.register_use;
  const mismatch = difference !== null && Math.abs(difference) > read.tolerance + 1e-6;
  const changed = draft.filter((v, i) => v !== original[i]).length;
  const bits = read.fail.reduce((b, f, i) => (held[i] ? b | f : b), 0);

  function edit(next: string[]) {
    setDraft(next);
    setConfirmed(false);
    setError(null);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      await api(readPath(read), "POST", { run_id: read.run_id, values: draft, reason, allow_mismatch: confirmed });
      onSaved();
    } catch (e) {
      setError(e as ApiError);
      setSaving(false);
    }
  }

  return (
    <form className="review" onSubmit={save}>
      <header>
        <h2>{read.meter_id}</h2>
        <p>{channelName(read.channel)} on {read.read_date}. {held.includes(true) ? reasonHeld(bits) : "Nothing to review"}.</p>
      </header>

      <dl className="facts">
        <div><dt>Intervals add up to</dt><dd>{fixed(total)} {unit}</dd></div>
        <div><dt>Register says</dt><dd>{read.register_use === null ? "No reading" : `${fixed(read.register_use)} ${unit}`}</dd>
          {read.register_use !== null && <small>{fixed(read.start_reg!)} to {fixed(read.end_reg!)}</small>}</div>
        <div><dt>Difference</dt><dd>{difference === null ? "Can't check" : `${fixed(Math.abs(difference) < 0.0005 ? 0 : difference)} ${unit}`}</dd>
          {difference !== null && <small>{mismatch ? "⚠ Outside" : "✓ Within"} the {read.tolerance} {unit} allowed</small>}</div>
      </dl>

      <Chart values={numbers} typical={read.typical} held={held} minutes={read.interval_min} unit={unit} />

      <div className="row">
        <h3>Values</h3>
        <label><input type="checkbox" checked={everything} onChange={(e) => setEverything(e.target.checked)} /> Show all intervals</label>
        <span className="grow" />
        {read.typical
          ? <button type="button" onClick={() => edit(fromTypical(read, held))}>Use typical values</button>
          : <span className="muted">No typical day to compare with</span>}
        <button type="button" disabled={!changed} onClick={() => edit(original)}>Undo changes</button>
      </div>
      <div className="table">
        <table>
          <thead><tr><th>Time</th><th className="n">Read</th><th className="n">Typical</th><th className="n">Value to bill ({unit})</th><th>State</th></tr></thead>
          <tbody>
            {draft.map((v, i) => (everything || held[i] || v !== original[i]) && (
              <tr key={i}>
                <td>{timeOf(i, read.interval_min)}</td>
                <td className="n">{read.values[i] ?? "None"}</td>
                <td className="n">{read.typical?.[i] ?? ""}</td>
                <td className="n"><input inputMode="decimal" value={v} aria-label={`Value at ${timeOf(i, read.interval_min)}`}
                    aria-invalid={!VALID.test(v)} onChange={(e) => edit(draft.map((x, k) => (k === i ? e.target.value.trim() : x)))} /></td>
                <td>{v !== original[i] ? "Changed" : held[i] ? "Held" : read.status[i] === "EST" ? "Estimated" : "Validated"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <label className="reason">Reason
        <input value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} placeholder="For example: customer confirmed EV charging" />
      </label>
      {mismatch && (
        <label><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} /> Save even though this doesn't match the register</label>
      )}
      {invalid > 0 && <p className="note">{invalid === 1 ? "1 interval needs" : `${invalid} intervals need`} a value of zero or more, with up to three decimals.</p>}
      {error && <p className="note" role="alert">{error.message} {error.status === 409 && <button type="button" onClick={onReload}>Reload</button>}</p>}
      <div className="row">
        <button className="primary" disabled={saving || invalid > 0 || !reason.trim() || (mismatch && !confirmed)}>
          {changed ? `Save ${changed} ${changed === 1 ? "change" : "changes"}` : "Accept as read"}
        </button>
        <span className="muted">Saved as a new version. Earlier versions are kept.</span>
      </div>

      <h3>History</h3>
      <ul className="history">
        {read.history.map((h) => (
          <li key={h.run_id}><b>{h.author || "Automatic check"}</b> {new Date(h.created_at).toLocaleString()}
            <br /><span className="muted">{h.reason || `${h.held} held, ${h.estimated} estimated`}</span></li>
        ))}
      </ul>
    </form>
  );
}

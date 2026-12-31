import { type FormEvent, StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiError, channelName, type Queue, type QueueItem, type Read, readPath, reasonHeld } from "./api";
import { Review } from "./Review";
import "./style.css";

const same = (a: QueueItem, b: QueueItem) => readPath(a) === readPath(b);

function SignIn({ onDone }: { onDone: (name: string) => void }) {
  const [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      onDone((await api<{ username: string }>("/session", "POST", Object.fromEntries(form))).username);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  return (
    <form className="sign-in" onSubmit={submit}>
      <h1>open-mdm</h1>
      <label>Username<input name="username" autoComplete="username" required autoFocus /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
      {error && <p className="note" role="alert">{error}</p>}
      <button className="primary">Sign in</button>
    </form>
  );
}

function Workspace({ user, onSignOut }: { user: string; onSignOut: () => void }) {
  const [days, setDays] = useState(30);
  const [filter, setFilter] = useState("");
  const [queue, setQueue] = useState<Queue | null>(null);
  const [selected, setSelected] = useState<QueueItem | null>(null);
  const [read, setRead] = useState<Read | null>(null);
  const [error, setError] = useState("");

  const failed = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) onSignOut();
    else setError((e as Error).message);
  }, [onSignOut]);

  useEffect(() => {
    let current = true;
    api<Queue>(`/queue?days=${days}`).then((q) => {
      if (!current) return;
      setQueue(q);
      setError("");
      setSelected((s) => (s && q.items.some((i) => same(i, s)) ? s : q.items[0] ?? null));
    }).catch(failed);
    return () => { current = false; };
  }, [days, failed]);

  const open = useCallback((item: QueueItem | null) => {
    let current = true;
    setRead(null);
    if (item) api<Read>(readPath(item)).then((r) => current && setRead(r)).catch(failed);
    return () => { current = false; };
  }, [failed]);
  useEffect(() => open(selected), [selected, open]);

  const reasons = [...new Set(queue?.items.map((i) => reasonHeld(i.fail_bits)))].sort();
  const items = queue?.items.filter((i) => !filter || reasonHeld(i.fail_bits) === filter) ?? [];

  function saved() {
    const at = items.findIndex((i) => same(i, selected!));
    setQueue({ ...queue!, items: queue!.items.filter((i) => !same(i, selected!)) });
    setSelected(items[at + 1] ?? items[at - 1] ?? null);
  }

  return (
    <>
      <header className="top">
        <h1>open-mdm</h1><span className="grow" /><span>{user}</span>
        <button onClick={() => api("/session", "DELETE").finally(onSignOut)}>Sign out</button>
      </header>
      <main>
        <nav aria-label="Reads to review">
          <div className="filters">
            <select aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
              <option value={1}>Latest day</option><option value={7}>Latest 7 days</option>
              <option value={30}>Latest 30 days</option><option value={90}>Latest 90 days</option>
            </select>
            <select aria-label="Reason" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">All reasons</option>{reasons.map((r) => <option key={r}>{r}</option>)}
            </select>
          </div>
          <h2>{queue ? `${items.length} to review` : "Loading"}</h2>
          <ul>
            {items.map((i) => (
              <li key={readPath(i)}>
                <button aria-current={!!selected && same(i, selected)} onClick={() => setSelected(i)}>
                  <span><b>{i.meter_id}</b><span className="muted">{i.read_date}</span></span>
                  <span>{reasonHeld(i.fail_bits)}</span>
                  <span className="muted">{channelName(i.channel)}, {i.held} of {i.intervals} intervals</span>
                </button>
              </li>
            ))}
          </ul>
        </nav>
        <section>
          {error && <p className="note" role="alert">{error}</p>}
          {read ? <Review key={`${readPath(read)}/${read.run_id}`} read={read} onSaved={saved} onReload={() => open(selected)} />
            : queue && !selected && <p className="empty">{queue.to ? "Nothing needs review in this period." : "No meter files have been loaded yet."}</p>}
        </section>
      </main>
    </>
  );
}

function App() {
  const [user, setUser] = useState<string | null | undefined>(undefined);
  const signOut = useCallback(() => setUser(null), []);
  useEffect(() => { api<{ username: string }>("/session").then((s) => setUser(s.username)).catch(signOut); }, [signOut]);
  if (user === undefined) return null;
  return user ? <Workspace user={user} onSignOut={signOut} /> : <SignIn onDone={setUser} />;
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);

import { type FormEvent, StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiError, channelName, type Queue, type QueueItem, type Read, readPath, reasonHeld } from "./api";
import { Accounts } from "./Accounts";
import { Bills } from "./Bills";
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

function ReviewQueue({ onError }: { onError: (e: unknown) => void }) {
  const [days, setDays] = useState(30);
  const [filter, setFilter] = useState("");
  const [queue, setQueue] = useState<Queue | null>(null);
  const [selected, setSelected] = useState<QueueItem | null>(null);
  const [read, setRead] = useState<Read | null>(null);
  useEffect(() => {
    let current = true;
    api<Queue>(`/queue?days=${days}`).then((q) => {
      if (!current) return;
      setQueue(q);
      setSelected((s) => (s && q.items.some((i) => same(i, s)) ? s : q.items[0] ?? null));
    }).catch(onError);
    return () => { current = false; };
  }, [days, onError]);

  const open = useCallback((item: QueueItem | null) => {
    let current = true;
    setRead(null);
    if (item) api<Read>(readPath(item)).then((r) => current && setRead(r)).catch(onError);
    return () => { current = false; };
  }, [onError]);
  useEffect(() => open(selected), [selected, open]);

  const reasons = [...new Set(queue?.items.map((i) => reasonHeld(i.fail_bits)))].sort();
  const items = queue?.items.filter((i) => !filter || reasonHeld(i.fail_bits) === filter) ?? [];

  function saved() {
    const at = items.findIndex((i) => same(i, selected!));
    setQueue({ ...queue!, items: queue!.items.filter((i) => !same(i, selected!)) });
    setSelected(items[at + 1] ?? items[at - 1] ?? null);
  }

  return (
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
          {read ? <Review key={`${readPath(read)}/${read.run_id}`} read={read} onSaved={saved} onReload={() => open(selected)} />
            : queue && !selected && <p className="empty">{queue.to ? "Nothing needs review in this period." : "No meter files have been loaded yet."}</p>}
        </section>
      </main>
  );
}

type Page = "review" | "accounts" | "bills";

function Workspace({ user, onSignOut }: { user: string; onSignOut: () => void }) {
  const [page, setPage] = useState<Page>("review");
  const [error, setError] = useState("");
  const failed = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) onSignOut();
    else setError((e as Error).message);
  }, [onSignOut]);
  const show = (next: Page) => { setPage(next); setError(""); };
  return (
    <>
      <header className="top">
        <h1>open-mdm</h1>
        <button className="tab" aria-current={page === "review"} onClick={() => show("review")}>Review</button>
        <button className="tab" aria-current={page === "accounts"} onClick={() => show("accounts")}>Accounts</button>
        <button className="tab" aria-current={page === "bills"} onClick={() => show("bills")}>Bills</button>
        <span className="grow" /><span className="who">{user}</span>
        <button onClick={() => api("/session", "DELETE").finally(onSignOut)}>Sign out</button>
      </header>
      {error && <p className="note banner" role="alert">{error}</p>}
      {page === "review" ? <ReviewQueue onError={failed} /> : page === "accounts" ? <Accounts onError={failed} /> : <Bills onError={failed} />}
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

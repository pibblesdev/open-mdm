import { type FormEvent, StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiError, channelName, type Queue, type QueueItem, type Read, readPath, reasonHeld } from "./api";
import { Accounts } from "./Accounts";
import { Bills } from "./Bills";
import { Review } from "./Review";
import "./style.css";

const same = (a: QueueItem, b: QueueItem) => readPath(a) === readPath(b);

const GOOGLE_ERRORS: Record<string, string> = {
  unknown: "That Google account hasn't been given access. Ask whoever runs this system to add it.",
  cancelled: "Google sign-in was cancelled.",
  expired: "That sign-in expired. Try again.",
  google: "Google sign-in didn't work. Try again.",
};

// Decoration for the sign-in page: a home's use, hour by hour, with one reading that needs a look.
const A_DAY = [22, 18, 16, 15, 16, 20, 34, 48, 42, 33, 30, 32, 36, 33, 31, 95, 44, 60, 72, 68, 58, 47, 36, 27];

function GoogleButton() {
  return (
    <a className="google" href="/api/google">
      <svg viewBox="0 0 48 48" width="20" height="20" aria-hidden="true">
        <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
        <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
        <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
        <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
      </svg>
      Sign in with Google
    </a>
  );
}

function SignIn({ onDone }: { onDone: (name: string) => void }) {
  const [error, setError] = useState(() => GOOGLE_ERRORS[new URLSearchParams(location.search).get("google") ?? ""] ?? "");
  const [google, setGoogle] = useState(false);
  useEffect(() => {
    if (location.search) history.replaceState(null, "", "/");
    api<{ google: boolean }>("/sign-in-options").then((o) => setGoogle(o.google)).catch(() => {});
  }, []);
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
    <div className="welcome">
      <header>
        <img className="logo" src="/logo.svg" alt="" />
        <h1>Open MDM</h1>
        <p>Checks every meter reading, repairs the bad ones and turns them into bills.</p>
        <div className="day" aria-hidden="true">{A_DAY.map((h, i) => <i key={i} style={{ height: `${h}%` }} />)}</div>
      </header>
      <form className="sign-in" onSubmit={submit}>
        <h2>Sign in</h2>
        <label>Username<input name="username" autoComplete="username" required autoFocus /></label>
        <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
        {error && <p className="note" role="alert">{error}</p>}
        <button className="primary">Sign in</button>
        {google && <GoogleButton />}
      </form>
    </div>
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
        <img className="logo" src="/logo.svg" alt="" />
        <h1>Open MDM</h1>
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

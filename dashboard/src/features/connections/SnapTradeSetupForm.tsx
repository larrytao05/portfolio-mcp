import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, saveSnapTradeSetup } from "../../api/client";

function safeMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422) return "SnapTrade did not accept these keys. Use the client ID and consumer key from your SnapTrade application.";
    if (error.status === 403) return "Only the desk owner can set up SnapTrade.";
    if (error.status === 429) return "Too many attempts. Wait a minute and try again.";
    if (error.status === 503) return "SnapTrade or secure key storage is unavailable. Nothing was saved; try again later.";
  }
  return "Saving failed. Nothing was saved; try again.";
}

export function SnapTradeSetupForm({ saved, onDone }: { saved: boolean; onDone: () => Promise<void> | void }) {
  const [clientId, setClientId] = useState("");
  const [consumerKey, setConsumerKey] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const keys = { clientId: clientId.trim(), consumerKey: consumerKey.trim() };
    setClientId("");
    setConsumerKey("");
    setError(null);
    setDone(false);
    setPending(true);
    try {
      await saveSnapTradeSetup(keys);
      if (mounted.current) { setDone(true); await onDone(); }
    } catch (failure) {
      if (mounted.current) setError(safeMessage(failure));
    } finally {
      if (mounted.current) setPending(false);
    }
  };
  return <form aria-label="SnapTrade setup" onSubmit={submit} autoComplete="off">
    <h3>SnapTrade setup</h3>
    <p><span className="badge">Read-only</span> {saved ? "SnapTrade keys are saved. Enter a new pair to replace them." : "Enter the client ID and consumer key of your SnapTrade application to make Charles Schwab and Fidelity available."} Keys are checked with SnapTrade, stored encrypted on the server and used right away, with no restart. They are never shown again, and they cannot place orders.</p>
    <label>Client ID<input type="password" name="snaptrade-client-id" autoComplete="off" spellCheck={false} value={clientId} onChange={(event) => setClientId(event.target.value)} disabled={pending} required maxLength={256} /></label>
    <label>Consumer key<input type="password" name="snaptrade-consumer-key" autoComplete="off" spellCheck={false} value={consumerKey} onChange={(event) => setConsumerKey(event.target.value)} disabled={pending} required maxLength={256} /></label>
    <button type="submit" disabled={pending || !clientId.trim() || !consumerKey.trim()}>{pending ? "Checking with SnapTrade…" : saved ? "Replace SnapTrade keys" : "Save SnapTrade keys"}</button>
    {pending && <p role="status">Checking these keys with SnapTrade…</p>}
    {done && !pending && <p role="status">SnapTrade keys saved. Charles Schwab and Fidelity are ready above.</p>}
    {error && <p role="alert">{error}</p>}
  </form>;
}

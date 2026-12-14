import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, linkAlpacaPaper, replaceConnectionCredentials } from "../../api/client";

type Target = { connectionId: string; version: number } | null;

function safeMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422) return "Alpaca rejected these keys. Use the API key and secret from your Alpaca paper account.";
    if (error.status === 409) return "This connection changed or is already linked. Refresh, then relink or replace the existing connection.";
    if (error.status === 404) return "This connection is no longer available.";
    if (error.status === 429) return "Too many attempts. Wait a minute and try again.";
    if (error.status === 503) return "Alpaca or secure credential storage is unavailable. Try again later.";
  }
  return "Linking failed. Try again.";
}

export function AlpacaPaperForm({ target, onDone, onCancel }: { target: Target; onDone: () => Promise<void> | void; onCancel?: () => void }) {
  const [apiKey, setApiKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const clear = () => { setApiKey(""); setSecretKey(""); };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const keys = { apiKey: apiKey.trim(), secretKey: secretKey.trim() };
    clear();
    setError(null);
    setPending(true);
    try {
      if (target) await replaceConnectionCredentials(target.connectionId, target.version, keys);
      else await linkAlpacaPaper(keys);
      if (mounted.current) await onDone();
    } catch (failure) {
      if (mounted.current) setError(safeMessage(failure));
    } finally {
      if (mounted.current) setPending(false);
    }
  };
  const label = target ? "Replace paper keys" : "Link paper account";
  return <form aria-label={target ? "Replace Alpaca paper keys" : "Link Alpaca paper account"} onSubmit={submit} autoComplete="off">
    <p><span className="badge">Paper</span> Keys are checked with Alpaca paper trading, then stored encrypted on the server. They are never shown again.</p>
    <label>API key ID<input type="password" name="alpaca-paper-key" autoComplete="off" spellCheck={false} value={apiKey} onChange={(event) => setApiKey(event.target.value)} disabled={pending} required maxLength={128} /></label>
    <label>Secret key<input type="password" name="alpaca-paper-secret" autoComplete="off" spellCheck={false} value={secretKey} onChange={(event) => setSecretKey(event.target.value)} disabled={pending} required maxLength={128} /></label>
    <button type="submit" disabled={pending || !apiKey || !secretKey}>{pending ? "Checking with Alpaca…" : label}</button>
    {onCancel && <button type="button" disabled={pending} onClick={() => { clear(); setError(null); onCancel(); }}>Cancel</button>}
    {pending && <p role="status">Validating with Alpaca paper trading…</p>}
    {error && <p role="alert">{error}</p>}
  </form>;
}

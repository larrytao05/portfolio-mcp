import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { getAccounts } from "../../api/client";
import {
  createMandate,
  getJobAlerts,
  getJobRuns,
  getSchedules,
  saveSchedule,
  updateMandate,
  type JobRun,
  type Mandate,
  type MandateTerms,
  type SavedRevision,
  type Strategy,
  type StrategySchedule,
} from "./strategiesApi";

function revisionLabel(revision: SavedRevision) {
  const params = revision.strategy === "rules" ? "saved rules"
    : Object.entries(revision.params).map(([name, value]) => `${name}=${value}`).join(", ");
  return `Revision ${revision.revision}${params ? ` · ${params}` : ""}`;
}

function RevisionPicker({ revisions, defaultValue, unpinned }: { revisions: SavedRevision[]; defaultValue?: number | null; unpinned?: boolean }) {
  return (
    <label>Strategy revision
      <select name="strategy_revision" required={!unpinned} defaultValue={defaultValue ?? (unpinned ? "" : revisions[0]?.revision)}>
        {unpinned && <option value="">Not pinned</option>}
        {revisions.map((revision) => <option key={revision.revision} value={revision.revision}>{revisionLabel(revision)}</option>)}
      </select>
    </label>
  );
}

function terms(mandate: Mandate, enabled: boolean): MandateTerms {
  return {
    allowed_symbols: mandate.allowed_symbols,
    max_position_weight: mandate.max_position_weight,
    max_daily_notional_usd: mandate.max_daily_notional_usd,
    max_daily_orders: mandate.max_daily_orders,
    max_daily_loss_pct: mandate.max_daily_loss_pct,
    max_drawdown_pct: mandate.max_drawdown_pct,
    market_hours_only: mandate.market_hours_only,
    enabled,
  };
}

function useStrategiesRefresh() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ["strategies"] });
}

function MandateForm({ strategy, mandate, onDone }: { strategy: Strategy; mandate?: Mandate; onDone: () => void }) {
  const refresh = useStrategiesRefresh();
  const accountsQuery = useQuery({ queryKey: ["accounts"], queryFn: getAccounts, enabled: !mandate });
  const taken = new Set(strategy.mandates.map((existing) => existing.account_id));
  const accounts = (accountsQuery.data?.accounts ?? []).filter((account) => !account.read_only && !taken.has(account.id));
  // The version the owner opened: a save over someone else's later edit is refused.
  const [version] = useState(mandate?.version);
  const mutation = useMutation({
    mutationFn: (form: FormData) => {
      const text = (name: string) => String(form.get(name) ?? "").trim();
      const revision = text("strategy_revision");
      // Saving never approves: approval is its own action on the saved terms.
      const input = {
        allowed_symbols: text("allowed_symbols").split(/[\s,]+/).filter(Boolean).map((symbol) => symbol.toUpperCase()),
        max_position_weight: text("max_position_weight"),
        max_daily_notional_usd: text("max_daily_notional_usd"),
        max_daily_orders: Number(text("max_daily_orders")),
        max_daily_loss_pct: text("max_daily_loss_pct"),
        max_drawdown_pct: text("max_drawdown_pct"),
        market_hours_only: form.get("market_hours_only") === "on",
        enabled: false,
        ...(revision ? { strategy_revision: Number(revision) } : {}),
      };
      return mandate
        ? updateMandate(mandate.id, { ...input, version: version ?? mandate.version })
        : createMandate({ ...input, strategy_id: strategy.id, account_id: text("account_id") });
    },
    onSuccess: async () => {
      await refresh();
      onDone();
    },
  });
  const title = mandate ? "Edit mandate terms" : "New mandate";

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    mutation.mutate(new FormData(event.currentTarget));
  }

  return (
    <form className="backtest-form" aria-label={title} onSubmit={submit}>
      <h4>{title}</h4>
      <p className="muted">
        A mandate bounds what this strategy may trade in one paper account. Saving leaves it awaiting approval:
        it authorizes no orders until you approve it.
      </p>
      <div className="backtest-form-fields">
        {!mandate &&
          <label>Account
            <select name="account_id" required>
              {accounts.map((account) => <option key={account.id} value={account.id}>{account.label}</option>)}
            </select>
          </label>}
        {strategy.strategy_revisions.length > 0 &&
          <RevisionPicker revisions={strategy.strategy_revisions} defaultValue={mandate?.strategy_revision}
            unpinned={mandate?.strategy_revision === null} />}
        <label className="backtest-form-wide">Allowed symbols
          <input name="allowed_symbols" type="text" required defaultValue={mandate?.allowed_symbols.join(", ")} autoCapitalize="characters" />
          <span className="muted">Separated by commas. Orders in any other symbol are refused.</span>
        </label>
        <label>Max position weight
          <input name="max_position_weight" type="number" step="any" min={0} max={1} required defaultValue={mandate?.max_position_weight ?? "0.25"} />
          <span className="muted">Share of the account, 0 to 1.</span>
        </label>
        <label>Max daily notional (USD)
          <input name="max_daily_notional_usd" type="number" step="any" min={0} required defaultValue={mandate?.max_daily_notional_usd ?? "5000"} />
        </label>
        <label>Max daily orders
          <input name="max_daily_orders" type="number" step={1} min={1} required defaultValue={mandate?.max_daily_orders ?? 5} />
        </label>
        <label>Max daily loss (%)
          <input name="max_daily_loss_pct" type="number" step="any" min={0} required defaultValue={mandate?.max_daily_loss_pct ?? "3"} />
        </label>
        <label>Max drawdown (%)
          <input name="max_drawdown_pct" type="number" step="any" min={0} required defaultValue={mandate?.max_drawdown_pct ?? "10"} />
        </label>
        <label className="desk-check">
          <input name="market_hours_only" type="checkbox" defaultChecked={mandate?.market_hours_only ?? true} />
          Market hours only
        </label>
      </div>
      <div className="backtest-form-actions">
        <button type="submit" disabled={mutation.isPending || (!mandate && !accounts.length)}>
          {mutation.isPending ? "Saving…" : "Save mandate"}
        </button>
        <button type="button" className="secondary-button" onClick={onDone}>Cancel</button>
        {!mandate && accountsQuery.isSuccess && !accounts.length &&
          <p className="state state-empty">Every account already has a mandate for this strategy.</p>}
        {mutation.isError && <p className="inline-alert" role="alert">Mandate not saved: {mutation.error.message}</p>}
      </div>
    </form>
  );
}

function MandateCard({ strategy, mandate }: { strategy: Strategy; mandate: Mandate }) {
  const [editing, setEditing] = useState(false);
  const refresh = useStrategiesRefresh();
  const approval = useMutation({
    mutationFn: (enabled: boolean) => updateMandate(mandate.id, { ...terms(mandate, enabled), version: mandate.version }),
    onSuccess: refresh,
  });
  const account = mandate.account_label ?? mandate.account_id;

  return (
    <section className="strategy-mandate" aria-label={`Mandate for ${account}`}>
      <div className="card-heading">
        <h4>Mandate · {account}</h4>
        <span className={`status ${mandate.enabled ? "" : "status-stale"}`}>{mandate.enabled ? "Approved" : "Awaiting approval"}</span>
      </div>
      <dl className="mandate-grid">
        <div><dt>Environment</dt><dd>{mandate.environment}</dd></div>
        <div><dt>Strategy revision</dt><dd>{mandate.strategy_revision === null ? "Not pinned" : `Revision ${mandate.strategy_revision}`}</dd></div>
        <div><dt>Allowed symbols</dt><dd>{mandate.allowed_symbols.join(", ")}</dd></div>
        <div><dt>Max position weight</dt><dd>{mandate.max_position_weight}</dd></div>
        <div><dt>Max daily notional</dt><dd>${mandate.max_daily_notional_usd}</dd></div>
        <div><dt>Max daily orders</dt><dd>{mandate.max_daily_orders}</dd></div>
        <div><dt>Max daily loss</dt><dd>{mandate.max_daily_loss_pct}%</dd></div>
        <div><dt>Max drawdown</dt><dd>{mandate.max_drawdown_pct}%</dd></div>
        <div><dt>Trading window</dt><dd>{mandate.market_hours_only ? "Market hours only" : "Any time"}</dd></div>
      </dl>
      {editing
        ? <MandateForm strategy={strategy} mandate={mandate} onDone={() => setEditing(false)} />
        : <div className="backtest-form-actions desk-actions">
          <button type="button" disabled={approval.isPending} onClick={() => approval.mutate(!mandate.enabled)}>
            {mandate.enabled ? "Revoke approval" : "Approve mandate"}
          </button>
          <button type="button" className="secondary-button" onClick={() => setEditing(true)}>Edit terms</button>
          {approval.isError && <p className="inline-alert" role="alert">Mandate not changed: {approval.error.message}</p>}
        </div>}
    </section>
  );
}

export function MandateForms({ strategy }: { strategy: Strategy }) {
  const [creating, setCreating] = useState(false);
  return (
    <>
      {strategy.mandates.length
        ? strategy.mandates.map((mandate) => <MandateCard key={mandate.id} strategy={strategy} mandate={mandate} />)
        : <p className="state state-empty">No mandate has been created for this strategy yet.</p>}
      {creating
        ? <MandateForm strategy={strategy} onDone={() => setCreating(false)} />
        : <div className="backtest-form-actions"><button type="button" className="secondary-button" onClick={() => setCreating(true)}>New mandate</button></div>}
    </>
  );
}

function ScheduleControls({ strategy, schedule }: { strategy: Strategy; schedule?: StrategySchedule }) {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (input: { strategy_revision: number; run_at: string; active: boolean }) => saveSchedule(strategy.id, input),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["strategies", "schedules"] }),
  });
  const revisions = strategy.strategy_revisions;
  const pinned = schedule?.strategy_revision ?? null;
  const covered = strategy.mandates.some((mandate) =>
    mandate.enabled && (mandate.strategy_revision === null || mandate.strategy_revision === pinned));

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    // Saving never activates: activation is its own action on the saved schedule.
    mutation.mutate({ strategy_revision: Number(form.get("strategy_revision")), run_at: String(form.get("run_at")), active: false });
  }

  return (
    <>
      {schedule
        ? <>
          <dl className="mandate-grid">
            <div><dt>Strategy revision</dt><dd>{pinned === null ? "Not pinned" : `Revision ${pinned}`}</dd></div>
            <div><dt>Runs at</dt><dd>{schedule.run_at} New York time</dd></div>
          </dl>
          {!covered && <p className="muted">No approved mandate covers revision {pinned}, so this schedule places no orders.</p>}
          {pinned !== null &&
            <div className="backtest-form-actions desk-actions">
              <button type="button" disabled={mutation.isPending}
                onClick={() => mutation.mutate({ strategy_revision: pinned, run_at: schedule.run_at, active: !schedule.active })}>
                {schedule.active ? "Pause schedule" : "Activate schedule"}
              </button>
            </div>}
        </>
        : <p className="state state-empty">No schedule has been saved for this strategy yet.</p>}
      {revisions.length
        ? <form className="backtest-form" aria-label="Schedule" onSubmit={submit} key={`${pinned}:${schedule?.run_at}`}>
          <p className="muted">
            A schedule runs exactly the revision you pick, once each trading day. Saving leaves it paused:
            it runs nothing until you activate it. Pick a time during market hours: a run at or after the close is missed.
          </p>
          <div className="backtest-form-fields">
            <RevisionPicker revisions={revisions} defaultValue={pinned} />
            <label>Run at (New York time)
              <input name="run_at" type="time" required min="09:30" max="15:59" defaultValue={schedule?.run_at ?? "09:45"} />
            </label>
          </div>
          <div className="backtest-form-actions">
            <button type="submit" disabled={mutation.isPending}>{mutation.isPending ? "Saving…" : "Save schedule"}</button>
          </div>
        </form>
        : <p className="muted">A schedule is pinned to a saved revision. Run a backtest first to record one.</p>}
      {mutation.isError && <p className="inline-alert" role="alert">Schedule not saved: {mutation.error.message}</p>}
    </>
  );
}

export function ScheduleForm({ strategy }: { strategy: Strategy }) {
  const schedulesQuery = useQuery({ queryKey: ["strategies", "schedules"], queryFn: getSchedules });
  const schedule = schedulesQuery.data?.schedules.find((candidate) => candidate.strategy_id === strategy.id);
  return (
    <section className="strategy-mandate" aria-label="Schedule">
      <div className="card-heading">
        <h4>Schedule</h4>
        {schedule && <span className={`status ${schedule.active ? "" : "status-stale"}`}>{schedule.active ? "Active" : "Paused"}</span>}
      </div>
      {schedulesQuery.isPending ? <p className="state" role="status">Loading schedule…</p>
        : schedulesQuery.isError ? <p className="inline-alert" role="alert">Schedules are unavailable.</p>
        : <ScheduleControls strategy={strategy} schedule={schedule} />}
    </section>
  );
}

function time(value: string) {
  return new Date(value).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", timeZone: "America/New_York" });
}

function runOutcome(run: JobRun) {
  const { code, decision } = run.detail;
  return [code, decision].filter((value) => typeof value === "string").join(" · ") || "—";
}

export function DeskActivity() {
  const runsQuery = useQuery({ queryKey: ["strategies", "job-runs"], queryFn: getJobRuns });
  const alertsQuery = useQuery({ queryKey: ["strategies", "job-alerts"], queryFn: getJobAlerts });
  const runs = [...(runsQuery.data?.runs ?? [])].reverse();
  const alerts = [...(alertsQuery.data?.alerts ?? [])].reverse();
  const day = runsQuery.data?.trading_date ?? alertsQuery.data?.trading_date;

  return (
    <section className="desk-activity" aria-label="Desk activity">
      <div className="card-heading">
        <h3>Recent job runs and alerts</h3>
        <span className="muted">{day ? `Trading day ${day} · New York time` : "No trading day recorded"}</span>
      </div>
      <div className="desk-activity-tables">
        <div>
          <h4>Job runs</h4>
          {runsQuery.isPending ? <p className="state" role="status">Loading job runs…</p>
            : runsQuery.isError ? <p className="inline-alert" role="alert">Job runs are unavailable.</p>
            : !runs.length ? <p className="state state-empty">No job has run yet.</p>
            : <div className="table-scroll"><table aria-label="Job runs">
              <thead><tr><th>Started</th><th>Job</th><th>Status</th><th>Outcome</th></tr></thead>
              <tbody>
                {runs.map((run) =>
                  <tr key={`${run.job}:${run.key}`}>
                    <td>{time(run.started_at)}</td>
                    <td>{run.key ? `${run.job} · ${run.key}` : run.job}</td>
                    <td>{run.status}</td>
                    <td>{runOutcome(run)}</td>
                  </tr>)}
              </tbody>
            </table></div>}
        </div>
        <div>
          <h4>Alerts</h4>
          {alertsQuery.isPending ? <p className="state" role="status">Loading alerts…</p>
            : alertsQuery.isError ? <p className="inline-alert" role="alert">Alerts are unavailable.</p>
            : !alerts.length ? <p className="state state-empty">No alert has been raised.</p>
            : <div className="table-scroll"><table aria-label="Alerts">
              <thead><tr><th>Raised</th><th>Alert</th><th>Delivery</th></tr></thead>
              <tbody>
                {alerts.map((alert) =>
                  <tr key={`${alert.job}:${alert.key}:${alert.code}`}>
                    <td>{time(alert.created_at)}</td>
                    <td><strong>{alert.title}</strong><br /><span className="muted">{alert.body}</span></td>
                    <td>{alert.sent_at ? "Sent" : alert.last_error ? "Failed" : "Not sent"}</td>
                  </tr>)}
              </tbody>
            </table></div>}
        </div>
      </div>
    </section>
  );
}

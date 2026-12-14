import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../api/client";
import { getDeskPreferences, saveDeskPreferences, type DeskPreferences } from "./deskApi";

const CONTACT_STATUS = {
  verified: "Verified",
  changed: "Changed since opt-in: alerts are held until you opt in again",
  unavailable: "Could not be checked: alerts are held",
} as const;

function failure(error: Error) {
  if (error instanceof ApiError && error.status === 409) return "These preferences changed elsewhere. The latest saved values are shown; try again.";
  return error.message;
}

export function DeskPreferencesPanel() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["desk", "preferences"], queryFn: getDeskPreferences });
  const preferences = query.data?.preferences;
  const mutation = useMutation({
    mutationFn: (change: Partial<Pick<DeskPreferences, "automation_enabled" | "email_alerts_enabled">>) => {
      const current = preferences as DeskPreferences;
      return saveDeskPreferences({
        automation_enabled: current.automation_enabled,
        email_alerts_enabled: current.email_alerts_enabled,
        version: current.version,
        ...change,
      });
    },
    onSuccess: (data) => queryClient.setQueryData(["desk", "preferences"], data),
    onError: () => queryClient.invalidateQueries({ queryKey: ["desk", "preferences"] }),
  });

  return (
    <section className="strategy-mandate" aria-label="Desk automation">
      <div className="card-heading">
        <h3>Desk automation</h3>
        {preferences &&
          <span className={`status ${preferences.automation_enabled ? "" : "status-stale"}`}>
            {preferences.automation_enabled ? "Running" : "Paused"}
          </span>}
      </div>
      {query.isPending ? <p className="state" role="status">Loading desk automation…</p>
        : query.isError || !preferences ? <p className="inline-alert" role="alert">Desk automation settings are unavailable.</p>
        : <>
          <p className="muted">
            Scheduled jobs run your active schedules on your own paper accounts. Turning them on never enables
            orders or approves a mandate: your trading safeguards and mandates still decide every order.
            They can be turned on only after you link a verified paper account.
          </p>
          <dl className="mandate-grid">
            <div><dt>Email alerts</dt><dd>{preferences.email_alerts_enabled ? "On" : "Off"}</dd></div>
            <div><dt>Alert address</dt><dd>
              {preferences.contact
                ? <>{preferences.contact.masked} · {CONTACT_STATUS[preferences.contact.status]}</>
                : "None: opting in uses your verified sign-in email"}
            </dd></div>
          </dl>
          <div className="backtest-form-actions desk-actions">
            <button type="button" disabled={mutation.isPending}
              onClick={() => mutation.mutate({ automation_enabled: !preferences.automation_enabled })}>
              {preferences.automation_enabled ? "Pause scheduled jobs" : "Run scheduled jobs"}
            </button>
            <button type="button" className="secondary-button" disabled={mutation.isPending}
              onClick={() => mutation.mutate({ email_alerts_enabled: !preferences.email_alerts_enabled })}>
              {preferences.email_alerts_enabled ? "Turn off email alerts" : "Email me alerts"}
            </button>
          </div>
          {mutation.isError && <p className="inline-alert" role="alert">Not saved: {failure(mutation.error)}</p>}
        </>}
    </section>
  );
}

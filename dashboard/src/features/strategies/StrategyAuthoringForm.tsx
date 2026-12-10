import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import {
  reviewRules,
  saveStrategy,
  type Condition,
  type Measure,
  type RuleMenu,
  type Rules,
  type Strategy,
  type StrategyRevision,
} from "./strategiesApi";

const FIXED = "value";

type MeasureDraft = { indicator: string; days: string; value: string };
type ConditionDraft = { key: number; left: MeasureDraft; op: string; right: MeasureDraft };
type Draft = {
  universe: string[];
  entry: ConditionDraft[];
  exit: ConditionDraft[];
  ranked: boolean;
  rankBy: MeasureDraft;
  rankOrder: string;
  rankTop: string;
  weighting: string;
  percent: string;
  rebalance: string;
};

let nextKey = 0;

function measureDraft(measure: Measure): MeasureDraft {
  if ("value" in measure) return { indicator: FIXED, days: "", value: measure.value };
  return { indicator: measure.indicator, days: measure.days === undefined ? "" : String(measure.days), value: "" };
}

function conditionDraft(condition: Condition): ConditionDraft {
  return { key: nextKey++, left: measureDraft(condition.left), op: condition.op, right: measureDraft(condition.right) };
}

function draftOf(rules: Rules): Draft {
  return {
    universe: rules.universe,
    entry: rules.entry.map(conditionDraft),
    exit: rules.exit.map(conditionDraft),
    ranked: rules.rank !== null,
    rankBy: measureDraft(rules.rank?.by ?? { indicator: "momentum", days: 60 }),
    rankOrder: rules.rank?.order ?? "highest",
    rankTop: String(rules.rank?.top ?? 1),
    weighting: rules.weight.kind,
    percent: rules.weight.percent ?? "",
    rebalance: rules.rebalance,
  };
}

const STARTING_RULES: Rules = {
  version: 1,
  universe: ["SPY"],
  entry: [{ left: { indicator: "price" }, op: "above", right: { indicator: "moving_average", days: 200 } }],
  exit: [],
  rank: null,
  weight: { kind: "equal_slots" },
  rebalance: "monthly",
};

function MeasureFields({ label, measure, menu, allowFixed, onChange }: {
  label: string;
  measure: MeasureDraft;
  menu: RuleMenu;
  allowFixed: boolean;
  onChange: (measure: MeasureDraft) => void;
}) {
  const indicator = menu.indicators.find((candidate) => candidate.name === measure.indicator);
  return (
    <>
      <select aria-label={label} value={measure.indicator} onChange={(event) => onChange({ ...measure, indicator: event.target.value })}>
        {menu.indicators.map((candidate) => <option key={candidate.name} value={candidate.name}>{candidate.label}</option>)}
        {allowFixed && <option value={FIXED}>A fixed number</option>}
      </select>
      {measure.indicator === FIXED
        ? <input aria-label={`${label} number`} type="number" step="any" required value={measure.value}
            onChange={(event) => onChange({ ...measure, value: event.target.value })} />
        : indicator?.min_days != null &&
          <input aria-label={`${label} days`} type="number" step={1} required min={indicator.min_days} max={menu.max_days}
            placeholder="Days" value={measure.days} onChange={(event) => onChange({ ...measure, days: event.target.value })} />}
    </>
  );
}

function ConditionList({ title, help, name, conditions, menu, onChange }: {
  title: string;
  help: string;
  name: string;
  conditions: ConditionDraft[];
  menu: RuleMenu;
  onChange: (conditions: ConditionDraft[]) => void;
}) {
  const replace = (key: number, change: Partial<ConditionDraft>) =>
    onChange(conditions.map((condition) => condition.key === key ? { ...condition, ...change } : condition));
  return (
    <fieldset className="rule-group">
      <legend>{title}</legend>
      <p className="muted">{help}</p>
      {conditions.map((condition, index) => {
        const label = `${name} condition ${index + 1}`;
        return (
          <div key={condition.key} className="rule-condition" role="group" aria-label={label}>
            <MeasureFields label={`${label} measure`} measure={condition.left} menu={menu} allowFixed={false}
              onChange={(left) => replace(condition.key, { left })} />
            <select aria-label={`${label} comparison`} value={condition.op} onChange={(event) => replace(condition.key, { op: event.target.value })}>
              {menu.operators.map((operator) => <option key={operator.name} value={operator.name}>{operator.label}</option>)}
            </select>
            <MeasureFields label={`${label} compared with`} measure={condition.right} menu={menu} allowFixed
              onChange={(right) => replace(condition.key, { right })} />
            <button type="button" aria-label={`Remove ${label.toLowerCase()}`}
              onClick={() => onChange(conditions.filter((candidate) => candidate.key !== condition.key))}>Remove</button>
          </div>
        );
      })}
      {conditions.length < menu.max_conditions &&
        <button type="button" onClick={() => onChange([...conditions, conditionDraft(STARTING_RULES.entry[0])])}>
          Add {name.toLowerCase()} condition
        </button>}
    </fieldset>
  );
}

function measureOf(draft: MeasureDraft, menu: RuleMenu): Measure {
  if (draft.indicator === FIXED) return { value: draft.value.trim() };
  const takesDays = menu.indicators.find((candidate) => candidate.name === draft.indicator)?.min_days != null;
  return takesDays ? { indicator: draft.indicator, days: Number(draft.days) } : { indicator: draft.indicator };
}

function rulesOf(draft: Draft, menu: RuleMenu): Rules {
  const conditions = (drafts: ConditionDraft[]) =>
    drafts.map(({ left, op, right }) => ({ left: measureOf(left, menu), op, right: measureOf(right, menu) }));
  return {
    version: menu.version,
    universe: menu.symbols.filter((symbol) => draft.universe.includes(symbol)),
    entry: conditions(draft.entry),
    exit: conditions(draft.exit),
    rank: draft.ranked ? { by: measureOf(draft.rankBy, menu), order: draft.rankOrder, top: Number(draft.rankTop) } : null,
    weight: draft.weighting === "fixed" ? { kind: "fixed", percent: draft.percent.trim() } : { kind: draft.weighting },
    rebalance: draft.rebalance,
  };
}

export function StrategyAuthoringForm({ menu, strategy, source, onSaved, onCancel }: {
  menu: RuleMenu;
  strategy?: Strategy;
  // The saved revision the form starts from; the latest when not given.
  source?: StrategyRevision;
  onSaved: (id: string) => void;
  onCancel: () => void;
}) {
  const queryClient = useQueryClient();
  const latest = strategy?.revisions[0];
  const start = source ?? latest;
  const [id, setId] = useState(strategy?.id ?? "");
  const [description, setDescription] = useState(start?.description ?? "");
  const [draft, setDraft] = useState(() => draftOf(start?.rules ?? STARTING_RULES));
  const review = useMutation({ mutationFn: reviewRules });
  const save = useMutation({
    mutationFn: saveStrategy,
    onSuccess: async (saved) => {
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
      onSaved(saved.id);
    },
  });
  const nextRevision = (latest?.revision ?? 0) + 1;

  // A review covers exactly what was sent; any later change needs a new one.
  function change(update: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...update }));
    review.reset();
    save.reset();
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.reset();
    review.mutate(rulesOf(draft, menu));
  }

  function toggle(symbol: string, checked: boolean) {
    change({ universe: checked ? [...draft.universe, symbol] : draft.universe.filter((held) => held !== symbol) });
  }

  return (
    <article className="strategy-detail" aria-label={strategy ? `Edit ${strategy.id}` : "New strategy"}>
      <div className="card-heading">
        <h3>{strategy ? `${strategy.id} · new revision` : "New strategy"}</h3>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
      <form className="authoring-form" aria-label="Strategy rules" onSubmit={submit}>
        <p className="muted">
          Pick rules from the menu below. Saving stores them as revision {nextRevision}; it does not trade, schedule or
          activate anything, and earlier revisions stay as they were.
          {start && ` This form starts from revision ${start.revision}.`}
        </p>
        <label>Name
          <input type="text" required maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_.:\-]*" value={id} disabled={Boolean(strategy)}
            onChange={(event) => { setId(event.target.value); save.reset(); }} />
          <span className="muted">Letters, digits, dot, dash, underscore or colon. It cannot be changed later.</span>
        </label>
        <label>Description
          <textarea required rows={3} maxLength={menu.max_description} value={description}
            onChange={(event) => { setDescription(event.target.value); save.reset(); }} />
          <span className="muted">Your own words, for people. It is stored and shown, and never run: only the rules below decide trades.</span>
        </label>
        <fieldset className="rule-group">
          <legend>Universe</legend>
          <p className="muted">The symbols the strategy may hold, up to {menu.max_symbols}. {draft.universe.length} chosen.</p>
          <div className="rule-symbols">
            {menu.symbols.map((symbol) =>
              <label key={symbol}>
                <input type="checkbox" checked={draft.universe.includes(symbol)} onChange={(event) => toggle(symbol, event.target.checked)} />
                {symbol}
              </label>)}
          </div>
        </fieldset>
        <ConditionList title="Buy when all of these are true" name="Buy" conditions={draft.entry} menu={menu}
          help="With no sell conditions, a symbol is held only while every buy condition is true. With none here, every symbol qualifies."
          onChange={(entry) => change({ entry })} />
        <ConditionList title="Sell when any of these is true" name="Sell" conditions={draft.exit} menu={menu}
          help="Optional. With sell conditions, a symbol bought stays held until one of them is true; then its weight is 0."
          onChange={(exit) => change({ exit })} />
        <fieldset className="rule-group">
          <legend>Ranking</legend>
          <label className="rule-check">
            <input type="checkbox" checked={draft.ranked} onChange={(event) => change({ ranked: event.target.checked })} />
            Hold only the top symbols by a score
          </label>
          {draft.ranked &&
            <div className="rule-condition">
              <label>Top<input type="number" step={1} required min={1} max={Math.max(draft.universe.length, 1)} value={draft.rankTop}
                onChange={(event) => change({ rankTop: event.target.value })} /></label>
              <MeasureFields label="Ranking score" measure={draft.rankBy} menu={menu} allowFixed={false} onChange={(rankBy) => change({ rankBy })} />
              <select aria-label="Ranking order" value={draft.rankOrder} onChange={(event) => change({ rankOrder: event.target.value })}>
                {menu.rank_orders.map((order) => <option key={order.name} value={order.name}>{order.label}</option>)}
              </select>
            </div>}
        </fieldset>
        <fieldset className="rule-group">
          <legend>Target weights</legend>
          <div className="rule-condition">
            <label>Weights
              <select value={draft.weighting} onChange={(event) => change({ weighting: event.target.value })}>
                {menu.weightings.map((weighting) => <option key={weighting.name} value={weighting.name}>{weighting.label}</option>)}
              </select>
            </label>
            {draft.weighting === "fixed" &&
              <label>Percent each
                <input type="number" step="any" required min={0.01} max={100} value={draft.percent} onChange={(event) => change({ percent: event.target.value })} />
              </label>}
            <label>Rebalance
              <select value={draft.rebalance} onChange={(event) => change({ rebalance: event.target.value })}>
                {menu.rebalances.map((rebalance) => <option key={rebalance.name} value={rebalance.name}>{rebalance.label}</option>)}
              </select>
            </label>
          </div>
          <p className="muted">A symbol that is not held always gets an explicit weight of 0, so it is sold rather than left alone.</p>
        </fieldset>
        <div className="backtest-form-actions">
          <button type="submit" disabled={review.isPending}>{review.isPending ? "Checking…" : "Review rules"}</button>
          {review.isError && <p className="inline-alert" role="alert">Rules not accepted: {review.error.message}</p>}
        </div>
      </form>
      {review.isSuccess &&
        <section className="rule-review" aria-label="Rules to review">
          <h4>Exactly what will run</h4>
          <p className="muted">Read back by the desk from the rules it checked. Nothing else is executed.</p>
          <ol>{review.data.rules_text.map((line) => <li key={line}>{line}</li>)}</ol>
          <div className="backtest-form-actions">
            <button type="button" className="button-primary" disabled={save.isPending || !id.trim() || !description.trim()}
              onClick={() => save.mutate({ id: id.trim(), description, rules: review.data.rules })}>
              {save.isPending ? "Saving…" : `Save as revision ${nextRevision}`}
            </button>
            {save.isError && <p className="inline-alert" role="alert">Not saved: {save.error.message}</p>}
          </div>
        </section>}
    </article>
  );
}

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getMemos, type Memo, type MemoRole } from "./researchApi";

const roleLabels: Record<MemoRole, string> = {
  macro: "Macro",
  research: "Research",
  post_trade_review: "Post-trade review",
};

const regimeLabels: Record<string, string> = {
  risk_on: "Risk on",
  neutral: "Neutral",
  defensive: "Defensive",
};

function scoreClass(score: string) {
  if (score.startsWith("-")) return "negative-value";
  return Number(score) === 0 ? "" : "positive-value";
}

function MemoCard({ memo }: { memo: Memo }) {
  const title = memo.symbol ?? (memo.regime ? regimeLabels[memo.regime] ?? memo.regime : roleLabels[memo.memo_role]);
  return (
    <li>
      <article className="memo-card" aria-label={`${roleLabels[memo.memo_role]} memo ${title} as of ${memo.as_of}`}>
        <div className="memo-heading">
          <div>
            <h3>{title}</h3>
            <p className="muted">{roleLabels[memo.memo_role]} · as of {memo.as_of} · {memo.token_name}</p>
          </div>
          <dl className="memo-scores">
            {memo.score !== null && <div><dt>Score</dt><dd className={scoreClass(memo.score)}>{memo.score}</dd></div>}
            {memo.confidence !== null && <div><dt>Confidence</dt><dd>{memo.confidence}</dd></div>}
          </dl>
        </div>
        {memo.earnings_flag && <p className="stale-note" role="note">Earnings are close for {memo.symbol}.</p>}
        <p className="memo-summary">{memo.summary}</p>
        {memo.catalysts && (memo.catalysts.bull.length > 0 || memo.catalysts.bear.length > 0) && (
          <div className="memo-catalysts">
            {memo.catalysts.bull.length > 0 &&
              <div><h4>Bull catalysts</h4><ul>{memo.catalysts.bull.map((item) => <li key={item}>{item}</li>)}</ul></div>}
            {memo.catalysts.bear.length > 0 &&
              <div><h4>Bear catalysts</h4><ul>{memo.catalysts.bear.map((item) => <li key={item}>{item}</li>)}</ul></div>}
          </div>
        )}
        {memo.invalidation_rule && <p className="memo-invalidation"><span className="muted">Invalidated if </span>{memo.invalidation_rule}</p>}
        {memo.sources.length > 0 && (
          <ul className="memo-sources" aria-label="Sources">
            {memo.sources.map((source) =>
              <li key={source}><a href={source} target="_blank" rel="noreferrer noopener">{source}</a></li>)}
          </ul>
        )}
      </article>
    </li>
  );
}

export function ResearchSection() {
  const [role, setRole] = useState<MemoRole | null>(null);
  const memosQuery = useQuery({ queryKey: ["memos", role], queryFn: () => getMemos(role) });
  const memos = memosQuery.data?.memos ?? [];

  return (
    <section id="research" className="content-section research-section" aria-labelledby="research-heading">
      <div className="section-heading">
        <div>
          <h2 id="research-heading">Research</h2>
          <p className="muted">Analyst memos and scores written by the desk's bots, newest first.</p>
        </div>
        <label className="backtest-run-picker">
          Memo type
          <select value={role ?? ""} onChange={(event) => setRole((event.target.value || null) as MemoRole | null)}>
            <option value="">All memos</option>
            {Object.entries(roleLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      </div>
      {memosQuery.isPending ? <p className="state" role="status">Loading memos…</p>
        : memosQuery.isError ? <p className="inline-alert" role="alert">Memos are unavailable.</p>
        : !memos.length ? <p className="state state-empty">{role ? `No ${roleLabels[role].toLowerCase()} memos have been written yet.` : "No memos have been written yet."}</p>
        : <>
          <ul className="memo-list" aria-label="Memos">{memos.map((memo) => <MemoCard key={memo.id} memo={memo} />)}</ul>
          {memosQuery.data?.next_before_id != null &&
            <p className="muted">Showing the {memos.length} most recent memos.</p>}
        </>}
    </section>
  );
}

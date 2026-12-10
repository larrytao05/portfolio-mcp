import { getJson } from "../../api/client";

export type Memo = {
  id: number;
  memo_role: "macro" | "research" | "post_trade_review";
  token_name: string;
  as_of: string;
  symbol: string | null;
  regime: string | null;
  score: string | null;
  earnings_flag: boolean | null;
  confidence: string | null;
  summary: string;
  catalysts: { bull: string[]; bear: string[] } | null;
  invalidation_rule: string | null;
  sources: string[];
  created_at: string;
};

export type MemoRole = Memo["memo_role"];

export function getMemos(role: MemoRole | null): Promise<{ memos: Memo[]; next_before_id: number | null }> {
  return getJson(role ? `/api/memos?memo_role=${role}` : "/api/memos");
}

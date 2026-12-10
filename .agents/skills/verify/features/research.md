# Research

## Sub-features

- `research-list`: every stored memo, newest first, with its type, symbol or regime, as-of date and writing token.
- `research-scores`: research score and confidence, macro regime and confidence, earnings flag, summary, catalysts, invalidation rule and sources.
- `research-filter`: **Memo type** narrows to Macro, Research or Post-trade review.
- `research-states`: no memos, no memos of the chosen type, loading and failed loads.

## Setup

An unseeded run proves the empty state. For data, run [`check_memos.py`](memos.md) on a fixture run; it leaves four valid rows written by real bot tokens (macro `Defensive`, research `SPY` and `VTI`, one post-trade review).

## How to get to it (user POV)

Click **Research** in **Primary navigation**; it opens the collapsed **Research** panel.

## Driving it with browser automation

1. On an unseeded run confirm **No memos have been written yet.**
2. After `check_memos.py`, reload. In the **Memos** list confirm four articles and that each value equals `GET /api/memos`: `SPY` Score `-1` Confidence `0.6`, `VTI` Score `0.35` Confidence `0.6`, `Defensive` Confidence `0.7` with its source link, and the post-trade review with its summary and no score.
3. Confirm each card names its type, as-of date and writing token (`verify-memo-<role>-N`).
4. Set **Memo type** to **Research**. Confirm only the SPY and VTI memos remain; set it back to **All memos**.
5. At 375×900 confirm cards stack, long sources wrap and the document does not widen.

## Gotchas

- The page reads the existing owner-only `GET /api/memos`; it adds no route. Bot tokens get 403 reading memos (`check_memos.py` proves it).
- Scores and confidence are shown exactly as stored strings; never rounded or recomputed.
- Memo text is written by bots. It must render as plain text, and sources only as `http(s)` links opened in a new tab.
- The fixture memos have empty catalysts and no invalidation rule; `ResearchSection.test.tsx` covers those fields, the earnings flag, and the failed load, and must be labeled as component evidence.
- The page shows the newest 100 memos and says so when more exist; there is no pagination control yet.

# CZSC daily buy-point evidence rules

**Rule version:** `czsc_daily_buy_points_v0.1.0`  
**Scope:** bounded daily sample validation only; not a production scanner.

## Output contract

Each candidate carries instrument, point type, rule version, status, signal/confirmation date, references to completed CZSC strokes or pivot zones, and numeric evidence. `STRUCTURAL_CANDIDATE` is deliberately not named `BUY` and is not an execution instruction. Missing required structure or momentum evidence is reported explicitly.

## Initial structural heuristics

- **1B:** three completed strokes in down/up/down order; the third downstroke makes a lower low than the first downstroke; CZSC exposes comparable price-power values and the third downstroke's value is weaker. Without comparable power, report `INSUFFICIENT_DIVERGENCE_EVIDENCE`, not a confirmed signal.
- **2B:** immediately after a qualifying 1B downstroke, a completed upstroke is followed by a completed downstroke whose low is above the 1B low.
- **3B:** after a CZSC pivot zone, a completed upstroke exceeds the pivot's upper boundary; the next completed downstroke holds above that boundary.

These are explicit, testable first-pass structural definitions, not a complete formalization of every Chan-theory interpretation. In particular, the 1B price-power proxy is not MACD divergence; broader trend context and lower-timeframe confirmation are not yet implemented. The report preserves these limitations so candidate counts cannot be mistaken for validated trading signals.

## Confirmation and look-ahead controls

Only `finished_bis` and `zs_list` exposed by the analyzer are evaluated. The final unfinished stroke is not promoted to a confirmed structure. Signal and confirmation dates are taken from the completed confirming stroke. The diagnostic refuses future-dated bars and requires an exact HFQ series and an as-of-date bar for each sampled instrument.

## Bounded diagnostic

Run after syncing the feature branch into the local checkout (or after merging its PR):

```bash
python scripts/diagnose_czsc_buy_points.py
```

Defaults: CNEquity root `F:\\cnequity`, start `2026-01-01`, as-of `2026-11-20`, five symbols per target board (maximum 20). Output: `reports/czsc_buy_point_evidence_20261120.json`.

The report includes per-board samples, per-symbol analysis status, strokes, pivot zones, signal evidence, CZSC version, CNEquity source receipts and source revisions. It does not call iWencai, write to the lake, backfill, train, backtest, or scan the full universe.

A successful diagnostic means the rules executed on all 20 samples. It does **not** prove rule correctness or authorize full-market scanning. Review candidate examples against CZSC charts and a human Chan-theory interpretation before changing rule definitions or expanding scope.

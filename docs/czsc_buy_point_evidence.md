# CZSC-native daily buy-point signals

**Integration version:** \`czsc_native_buy_points_v1\`  
**Scope:** bounded daily sample validation only; not a production scanner.

## Design rule

This project does not reimplement Chan buy-point indicators. It calls the registered signal functions provided by the installed CZSC package through \`czsc.generate_czsc_signals\`. CZSC owns the signal algorithms, structural interpretation, and versioned behavior. This repository only supplies exact HFQ daily bars, selects the native signal configuration, records the returned signal key/value and date, and retains CNEquity receipts.

## Native CZSC signal functions

| Buy point | CZSC function | Configuration |
|---|---|---|
| 1B | \`cxt_first_buy_V221126\` | Daily, \`di=1\` |
| 2B | \`cxt_second_bs_V230320\` | Daily, \`di=1\`, \`SMA(21)\` |
| 3B | \`cxt_third_buy_V230228\` | Daily, \`di=1\` |

The upstream CZSC signal documentation describes:
- 1B as trying a series of recent stroke lengths and applying CZSC's shared \`check_first_buy\` structural check.
- 2B as an MA-assisted second buy/sell signal; the integration explicitly selects SMA with a 21-period window.
- 3B as CZSC's own stroke-based third-buy auxiliary signal.

Upstream references:
- [CZSC repository](https://github.com/waditu/czsc)
- [1B signal source and contract](https://github.com/waditu/czsc/blob/master/.claude/skills/signal-functions/references/signals/cxt_first_buy_V221126.md)
- [2B signal source and contract](https://github.com/waditu/czsc/blob/master/.claude/skills/signal-functions/references/signals/cxt_second_bs_V230320.md)
- [3B signal source and contract](https://github.com/waditu/czsc/blob/master/.claude/skills/signal-functions/references/signals/cxt_third_buy_V230228.md)
- [CZSC batch signal API example](https://github.com/waditu/czsc/blob/master/docs/examples/05_signals.py)

The 2B function is explicitly an MA-assisted signal. The 3B function is the upstream "笔三买辅助" signal. We do not rename these functions or claim they are interchangeable with every interpretation of classical Chan theory.

## Time integrity

The diagnostic calls CZSC's batch signal generator, which updates its signal engine sequentially over the supplied bars and returns a row-wise signal series. The configured warmup bars are processed before output begins. Historical signals are therefore taken from the signal value emitted at that row, not inferred from a final-window analyzer's completed strokes or pivot zones.

Default warmup is 60 daily bars. With fewer bars available, the effective warmup is bounded to leave at least one output row. Each returned event retains:
- instrument and signal date;
- exact CZSC signal function;
- native signal key and native signal value;
- CZSC package version;
- the signal configuration used.

No custom divergence proxy, stroke sequence, pivot breakout, pullback, or confirmation formula is applied in this repository.

## Bounded diagnostic

Run after syncing this branch or merging its PR:

\`\`\`bash
python scripts/diagnose_czsc_buy_points.py
\`\`\`

Defaults: CNEquity root \`F:\\cnequity\`, start \`2026-01-01\`, as-of \`2026-11-20\`, five symbols per target board (maximum 20), and 60 warmup bars. Output: \`reports/czsc_native_buy_point_signals_20261120.json\`.

The schema-v3 report includes every daily CZSC signal row (including native inactive/“其他” values), emitted signal events, first-appearance dates, and lifecycle episodes. An episode continues only while the same native signal value remains active on consecutive emitted trading rows; it closes on the first inactive row or a native value change. `last_active_date` is the last active session, while `end_date` is the first inactive/changed session; a final still-active episode is marked `window_end`. These are signal-state intervals, not trade holding periods. The report also retains signal configuration, CZSC version, CNEquity source receipts and source revisions. It does not call iWencai, write to the lake, backfill, train, backtest, or scan the full universe.

A successful diagnostic means the native CZSC signal API executed for all sampled symbols. It does not establish profitability, authorize full-market scanning, or replace later chart review and strategy validation.

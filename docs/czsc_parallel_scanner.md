# CZSC parallel full-market scanner

**Status:** implementation baseline  
**Strategy route:** parallel to the frozen Qlib + LightGBM route  
**Schedule:** after each completed SH/SZ exchange session  
**Universe:** Shanghai/Shenzhen main board, ChiNext, STAR Market; exclude BSE

## 1. Boundaries

This is a separate strategy package under `ashare_quant.chan`. It must not change the existing weekly LightGBM strategy, its interfaces, or its acceptance gates. Both routes continue to consume CNEquity through the existing receipt-backed adapter. The scanner is research-only: it writes candidate and signal-history records; it does not place orders or invoke the backtest engine.

Do not change the `cnequity==0.21.0` dependency pin as part of this work. CZSC and pywencai are optional dependencies so the existing base installation and CI remain usable without them.

## 2. Universe contract

The date-specific eligible symbol set must come from `CNEquityAdapter.point_in_time_universe(as_of_date)`, never from today's instrument master alone. Apply a second, explicit board-code allowlist:

- Shanghai main board: `600xxx`, `601xxx`, `603xxx`, `605xxx`
- STAR Market: `688xxx`, `689xxx`
- Shenzhen main board: `000xxx`, `001xxx`, `002xxx`, `003xxx`
- ChiNext: `300xxx`, `301xxx`

All other prefixes are excluded. The allowlist is a board filter, not a substitute for CNEquity's point-in-time admission. ST/risk-warning, suspended, non-trading and incomplete-data cases must remain explicit exclusion reasons rather than being silently dropped.

## 3. Data contract

- Use the existing CNEquity adapter and its replayable receipts/revision pinning.
- Signal calculations use a consistent HFQ-adjusted OHLC series; raw OHLC is retained as source evidence and must never be mixed into an adjusted series.
- Read the official exchange calendar and the date-specific universe from CNEquity.
- Daily mode runs only after the requested session is confirmed as a completed trading session.
- Missing bars, duplicate (instrument, date) keys, non-finite prices, invalid OHLC ordering, adjustment gaps, or source revision drift fail closed for the affected run/security.
- No direct Parquet path construction, secondary market-data provider, lake writes, or backfill.

The existing adapter currently exposes daily bars and strict HFQ evidence. Minute bars are a later extension and must be added only after the corresponding CNEquity dataset/API and receipt contract are verified; do not silently synthesize minute data from daily bars.

## 4. Optional iWencai pre-screening

The scanner can optionally call the community `pywencai` package before loading daily bars:

- Install the optional dependency with `pip install -e ".[wencai,chan]"`.
- The runtime needs a valid iWencai Cookie in the `WENCAI_COOKIE` environment variable. Do not put Cookie values in source code, committed config, logs, test fixtures, or query receipts.
- The original pywencai distribution uses Node.js 16+ for JavaScript token generation; install Node.js separately and validate the local runtime before enabling live queries.
- Use `load_daily_scan_input(..., wencai_query="...")` to enable the pre-screen. With no query, the existing CNEquity-only flow is unchanged.
- The query result is intersected with the CNEquity date-specific PIT universe and board allowlist. Only the intersection is passed to the daily-bar reader.
- Query errors, ambiguous code columns, malformed codes, and empty results fail closed by default. A result that reaches the configured page cap is treated as potentially truncated and also fails closed. There is no silent fallback to the full universe or a different provider.
- The adapter records the query text/hash, fetch time, returned row count, normalized symbols and PIT intersection. It does not record Cookie material.
- Keep requests low-frequency and use a bounded page count. Do not parallelize per-symbol queries or use pywencai as a high-frequency market-data feed.

iWencai is a live screening source, not a historical point-in-time universe provider. Its current results must not be used to reconstruct historical candidates or to backtest past dates. Historical research must build candidate sets from CNEquity data and facts available as of each historical date. The pywencai package is community-maintained and upstream query behavior can change; live connectivity remains an explicit operational acceptance check.

## 5. CZSC engine contract

Use the upstream `czsc` package as the structural engine. Keep CZSC imports lazy and behind the optional dependency boundary. Convert canonical rows into the exact CZSC bar type/API supported by the installed CZSC version. Do not duplicate CZSC's inclusion, fractal, stroke or pivot algorithms in project code.

Persist the engine/package version and configuration with each run. Expose the structural output needed by the scanner: fractals, strokes, segments (when available from the supported CZSC API), and pivot zones. A structure that is not exposed by the selected CZSC version must be marked unavailable; do not fabricate it.

First-, second- and third-class buy points must be implemented as separately versioned, testable signal rules over confirmed CZSC structures. A signal is not eligible until its confirming bar is closed. Do not use a provisional last fractal/stroke as a confirmed historical signal. Every signal record must carry its rule version, structure references, signal date, confirmation date, source revision identity and timeframe.

## 6. Multi-timeframe scan

Initial daily-close workflow:

1. Resolve the completed exchange session from the CNEquity calendar.
2. Read the historical eligible universe for that session.
3. Apply board and explicit risk/trading-status filters.
4. Optionally intersect live iWencai candidates when a query template is explicitly configured.
5. Read sufficient daily history in bounded batches through the adapter.
6. Run CZSC structural analysis per instrument.
7. Evaluate buy-point rules on confirmed structures.
8. Evaluate cross-timeframe alignment only where the required source bars are actually available and complete.
9. Rank eligible candidates using a transparent, versioned score; preserve individual rule flags and raw components.
10. Persist the run, candidates, exclusions and signal lifecycle transitions atomically.

The initial implementation must not claim minute-level multi-timeframe confirmation until a receipt-backed minute-bar reader is verified. Daily/weekly/monthly bars may be derived from daily bars only with an exchange-calendar-aware aggregation implementation and tests.

## 7. Signal lifecycle and storage

Use an append-only run history and stable signal identity. Lifecycle states:

- `ACTIVE`: confirmed and still structurally valid
- `CONFIRMED`: a new signal was confirmed in this run
- `INVALIDATED`: its invalidation condition was confirmed
- `EXPIRED`: configured maximum age elapsed without confirmation/continuation
- `SUPERSEDED`: a newer signal of the same instrument/rule/timeframe replaced it

Never overwrite prior run output. Store signal identity, instrument, signal type (1/2/3 buy), timeframe, signal/confirmation dates, reference stroke/pivot IDs, score and components, lifecycle state, invalidation/expiry reason, CZSC/rule versions, CNEquity receipts/revisions and run ID. Daily output should expose three candidate lists and a combined ranked list.

SQLite is suitable for the first local history store; schema migrations must be explicit and idempotent. Output serialization must be deterministic.

## 8. Validation gates

Synthetic tests only in the first implementation stage:

- board-prefix inclusion/exclusion and historical-universe intersection;
- session/date handling and incomplete-bar rejection;
- raw/adjusted price-basis separation and receipt/revision drift;
- CZSC conversion and stable structure extraction;
- buy-point rule fixtures including confirmation timing and invalidation;
- multi-timeframe missing-data behavior;
- ranking determinism and score-component explainability;
- lifecycle transitions and append-only history;
- repeat-run idempotency and atomic persistence;
- iWencai code normalization, PIT intersection, empty/error handling and credential redaction.

No local CNEquity lake scan, bulk backfill, model training, or real backtest is part of this implementation stage.

# Observation History and ETA

## Collection

- `position_observations`: one row per `(vehicle_id, observed_at)`. `observed_at`
  is ATIME converted from Ekaterinburg time to UTC; `received_at` is server time.
  The original coordinates, speed/course, route version, confirmed direction and
  quality status are retained. Duplicate polls do not create new rows.
- `stop_visits`: first observation within 60 m, departure beyond 90 m with forward
  movement. Arrival and departure are separate source timestamps. The key is
  `(trip_id, stop_index)`, so repeated stop IDs in loops remain distinct.
- `segment_observations`: departure-to-arrival time between adjacent visits in
  the same trip/version/direction. No samples across skipped stops, GPS jumps,
  route changes, or source-time gaps above 120 seconds. Accepted durations are
  10-1800 seconds, with a 35 m/s plausibility ceiling.

These are sampled events, not exact door-opening times. Sampling interval,
GPS radius and curved track geometry introduce uncertainty. Retaining raw fixes
and visits allows a later detector to be evaluated/replayed without trusting the
current aggregate. Legacy history tables are untouched and excluded from ETA.

Direction starts unknown and requires a unique forward sequence near two
different stops, at least 100 m apart. Course alone cannot lock or flip direction.
A terminal must be observed before reversal; departure uses distance from the
closest approach, not distance moved in one poll. Long gaps require reacquisition,
except a stationary tram still at the same fix. Catalog changes reset affected
journeys. These conservative rules can temporarily omit uncertain arrivals.

Source time more than 30 seconds in the future or 120 seconds old cannot advance
the journey. Old valid journeys remain visible with no ETA for up to 6 hours;
this bounds vehicles that have left service and never report again. Missing or
malformed ATIME is not replaced with server time to manufacture training samples.

## Statistics and ETA

Every five minutes PostgreSQL calculates `percentile_cont` p25/median/p75
independently for each group from raw samples. The default ETA uses the first
available group in this order.

1. Same day of week and hour, at least 5 samples.
2. Same hour across all days, at least 8 samples.
3. All times, at least 10 samples.

The local time zone is Asia/Yekaterinburg. Runs use departure time and dwell
uses arrival time. For later stops the estimated times advance the calendar,
including across midnight. Directions, stop occurrences and route versions
never mix. Diagnostics count only groups that reach their sample minimum.

ETA adds run medians and intermediate dwell medians, scaling the first segment by
remaining straight-line distance. It does not apply instantaneous speed to the
entire remaining route. With insufficient history, fallback uses 18 km/h and
20 seconds per intermediate stop. This is explicitly labeled `fallback` or
`mixed`; `history` means the contributing run/dwell estimates are historical.
Bounds are sums of component quantiles, not calibrated confidence intervals.
Curved-segment remaining-distance estimation is still approximate.

Default countdown is capped at 30 seconds per actual observation and disabled at speed 0.
After 120 seconds without a valid new fix, ETA is null, not an ever-decreasing
fiction. The full arrival snapshot is retained; filtering precedes the 15-row cap.

## Optional motion forecast

The checkbox affects only the current browser session. Vehicle REST and
WebSocket payloads keep `lat`, `lon` and `timestamp` as observed. The nullable
`forecast` contains `valid_for_seconds`, a `path` of
`[seconds_since_timestamp, latitude, longitude]` and its own `next_stops`.
The first point is the GPS fix. Both sets of arrival estimates already include
the source delay as of the poll. The browser only interpolates the position.

The map uses a shared animation frame for moving forecasts. It samples the
timed path using the age of the real fix and preserves fractional pixels at
low zoom levels. When a new fix arrives the GPS dot moves immediately. The
marker can take up to three seconds to join the updated prediction, following
its bends from the nearest point on the elapsed path. Duplicate timestamps
cannot restart this transition. A route or direction change, a gap over
60 seconds or a separation over 120 m from the new path skips the transition.
The trail starts at the latest GPS fix throughout. Visual smoothing has no
effect on recorded samples, ETA or the forecast horizon.

Animation stops at the last waypoint. A hidden tab resumes at the current
source age. With reduced motion enabled, the map samples the forecast once
per second and skips animated corrections. Disabling the checkbox or losing
a usable forecast restores the actual marker immediately.

The backend matches two consecutive accepted fixes up to 60 seconds apart to
one outgoing segment of the confirmed direction. It uses ordered ETTU
`full_path` waypoints, including unnamed points, and rejects gaps in the path,
ambiguous matches, offsets over 45 m and forward progress below 8 m. A current
visit, zero speed, an implausible movement or a lost signal suppresses motion.

Speed weights are 50% measured progress, 25% reported velocity and 25% typical
segment speed. Typical speed uses the calendar estimate below and the measured run
length between the 90 m departure and 60 m arrival radii. It falls back to
5 m/s. These weights are heuristics. The projection stops at the earliest of
60 seconds, 200 m or entry to the next stop's 60 m radius. The remaining
distance uses typical speed. Later stops retain their run and dwell estimates.
The forecast countdown uses the original projected travel time plus any
positive arrival correction, capped at 60 seconds. A new accepted fix replaces
the forecast. Repeated ATIME cannot extend the horizon.

`GET /api/stops/{id}/arrivals?forecast=true` applies the same correction before
sorting and limiting the response. `gps_adjusted` identifies an active correction
and `timestamp` carries the observation time. Without a usable projection the
client keeps the GPS point and the default ETA. After 120 seconds without a
fresh observation the ETA disappears. Predicted positions never enter the
tracker, stop detector, training history or database.

### Calendar estimates

When motion is available the optional forecast combines the run and dwell
profiles from broadest to most specific. It starts with all times, then the
local hour, then that hour on Monday–Friday or Saturday–Sunday (8 samples
minimum), then that hour on the exact day of the week. The remaining minimums
are the same as for default ETA. The first qualifying group is used in full.
Each later group of size `n` gets weight `n / (n + 40)`, with the rest of the
weight on the estimate so far. For example, 5 Tuesday observations get 11%
weight and 40 get 50%. The same blend applies to each of the three quantiles.
These are smoothed estimates. Counts overlap, so the reported count belongs
to the most specific qualifying group.

This calendar uses the day of the week without holiday overrides. It has no
explicit weather or seasonal input. Recent observed delays can affect the
correction below. Both sides of the live calibration comparison use the same
calendar profile. To evaluate the calendar separately, freeze the history
before the test period, excluding runs and visits that ended after the cutoff.
Compare the two lookups on subsequent observations at the same departure or
arrival time. For multi-stop tests advance each estimate by its own predicted
run and dwell times, without reading subsequent actual times until scoring.

### Learning from later fixes

When recording is enabled, the forecast also measures the signed errors of
the original formula against fresh observations. The two corrections are
independent. They only affect the optional forecast. Long-term run and dwell
quantiles continue to refresh every five minutes.

- For speed, the next accepted GPS fix must still be on the same segment
  5–45 seconds later and outside a stop visit. Observed progress is compared
  to the uncorrected speed. Groups distinguish approaching a stop (under 100 m
  remaining) and the difference between reported and measured speed, rounded
  to metres per second and clipped to ±2.
- For ETA, the first eligible prediction on each approach is compared with
  the confirmed visit at the next sequence index within 300 seconds. A GPS
  jump, skipped visit, change of trip or unconfirmed direction drops the target.
  Learning uses time from ATIME to arrival, including approaches completed
  during transmission. Live accuracy reporting separately scores future arrivals.
  Standing at a stop and polling the same timestamp do not add samples.

Each group is specific to route, version and direction. It keeps at most 80
errors from the last 90 minutes. Fewer than five samples produce no correction.
The median error is capped at ±2.5 m/s or ±30 seconds, then weighted by
`n / (n + 5)`. Speed changes are further limited to 40%. ETA uses 65% of its
weighted error and cannot shorten the original estimate by more than 40%.
The projected path still starts at the real fix and obeys the same limits.

At startup the backend replays up to 40,000 recent rows in receive order
against the current catalog and statistics to warm the correction model.
This is an approximation using today's statistics. It creates no live
journeys, persisted history or forecasts sent to clients. A failed replay
leaves the baseline available and calibration starts with live observations.
The `calibration` section of diagnostics shows cumulative sample counts since
startup (including replay) and the number of currently adjusted vehicles.

### Live comparison

From `backend`, with `httpx` and `websockets>=12` installed, run

```sh
python -B -m tests.monitor_forecast --base-url http://localhost:3000 --seconds 3600 --grace 300
```

The monitor collects unique observations for an hour and allows five more
minutes for pending observations to resolve. It prints aggregate JSON every
five minutes and at completion. `position_m` compares the last real point and
the projection at a subsequent GPS timestamp. `within_5s_m` keeps comparisons
within five seconds of the original receipt time. `future_eta_s` uses actual
entries into the 60 m stop radius after receipt. A missed visit cannot be scored.

With corrections, vehicle forecasts include `speed_adjustment_mps`,
`eta_adjustment_seconds`, `reference_path` and `reference_eta_seconds`.
The monitor uses the latter two in `reference_vs_forecast` to compare against
the uncorrected formula on the same fixes. Counts may differ between metrics
and multiple predictions can refer to the same eventual arrival.

## Retention and Operations

Set these in the ignored server `.env`, then recreate the backend:

```dotenv
HISTORY_RECORDING_ENABLED=true
POSITION_RETENTION_DAYS=30
SAMPLE_RETENTION_DAYS=180
```

```sh
docker compose up -d --no-deps backend
curl --fail http://127.0.0.1:3000/api/health
curl --fail http://127.0.0.1:3000/api/diagnostics
```

Maintenance deletes expired new-table records in indexed batches of 5,000,
at most 20 batches per table per run. There is no startup wipe. Failed writes
remain queued for retry; each queue is capped at 10,000 rows, with explicit
overflow/error counters. A process crash can lose an uncommitted in-memory batch.
Database uniqueness protects against duplicate inserts after retries/restarts.

Diagnostics include `history` counters, queue sizes, last statistics refresh,
and `journeys` with direction status, passed index and route version. Collection
can be paused by setting the flag false; this does not delete stored data.

## Verification

```sh
cd backend
python -m pytest -q
cd ../frontend
node --test tests/*.test.mjs  # Node 24, native TypeScript stripping
npm run build
```

`python -m tests.integration_history` additionally checks PostgreSQL deduplication,
visit upserts, real quantiles, catalog rollback, stop-cache freshness and retention.
It requires `DATABASE_URL` plus `TRAM_TEST_DATABASE` naming an EMPTY disposable
database starting with `tram_test_`, with PostGIS installed. Never point it at
the application database. The test refuses other database names.

`python -m tests.shadow_live` reads live ETTU data for about three minutes without
publishing or writing to any database. It reports confirmed journeys, accepted
observations, rejected fixes, visits and candidate segment samples.

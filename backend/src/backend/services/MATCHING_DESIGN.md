# Matching system design (current + upgrades)

This document explains how matching works in Routed today and the upgrades added to address:
- static weights
- ranking beyond score
- real-time vs batch tradeoffs
- deeper explainability
- scalability to large trip volumes

## 1) Where the logic lives

- **Match creation + scoring**: `backend/src/backend/services/match_service.py`
- **Match API** (list + detail + accept/reject): `backend/src/backend/routes/match/match.py`
- **Trip API** triggers background matching after create/update: `backend/src/backend/routes/trip/trip.py`
- **Async job**: `backend/src/backend/workers/tasks.py`
- **Knowledge graph scoring/explanations**: `backend/src/backend/graph/knowledge_graph.py`
- **Caching**: `backend/src/backend/services/match_cache.py` (Redis, short TTL)
- **Feedback + learning**:
  - `backend/src/backend/models/match_feedback.py`
  - `backend/src/backend/services/match_feedback.py`
  - `backend/src/backend/services/adaptive_weights.py`

## 2) Baseline flow (batch / async)

### Trigger
When a trip is created or updated (and stays `PLANNED`), the backend queues a task:
- `calculate_matches_for_trip_id.delay(trip_id)` → `MatchService.calculate_matches_for_trip(trip, db)`

### Candidate retrieval (prefilter)
The first-stage filter is designed to be cheap SQL:
- same `location_id`
- status `PLANNED`
- not the same trip
- **date overlap** (SQL overlap condition)
- optional **budget band prefilter** if the source trip has a budget

This keeps the candidate set small before any heavier scoring runs.

### Hard match rules
Pairs are only matched if:
- different users (no self-matching)
- valid dates on both trips
- overlapping date ranges

### Persistence
Matches are stored idempotently in Postgres as `Match` rows:
- `match_start/match_end` are the exact overlap window
- `status` starts at `pending`
- `score` is a 0–100 compatibility score

## 3) Scoring (components + weights)

Matching uses **component scores** plus **weights**:

- **Overlap score (0–100)**: percent of trip A’s duration that overlaps with trip B
- **Interest score (0–100)**:
  - primary: Neo4j graph-based similarity (cached in Redis by trip pair)
  - fallback: embeddings (if trained)
  - fallback: Jaccard similarity on raw interest lists
- **Budget score (0–100)**: proximity of budgets, neutral 50 if missing

### Static weights (baseline)
Default weights are:
- overlap 0.30
- interests 0.40
- budget 0.30

This is simple and stable, but not personalized.

## 4) Ranking layer (score ≠ rank)

Scoring produces a compatibility number; ranking decides what to show first.

Routed now has a first-pass ranking hook in `MatchService.rank_candidates()`:
- primary: score
- secondary: lightweight recency boost (if trip has a `created_at` field)

This is intentionally minimal so it can be safely extended to:
- diversity (avoid showing near-duplicates)
- user preference boosts (e.g. budget-sensitive users)
- exploration vs exploitation (avoid “local maxima”)

## 5) Explainability (what users see)

The match API now returns an explanation object that can include:
- shared interests (Neo4j explanation when available)
- overlap days
- budget similarity
- **score components** (overlap/interest/budget)
- **weights used**
- **why_this_match** summary
- **comparative context** (“highest ranked in this set” / “ranked top X% among these results”)

This answers “why this match” and “why this match is better than others”.

## 6) Hybrid real-time vs batch

### Batch (default)
Batch compute via async tasks is great for:
- fast page loads (precomputed matches)
- predictable backend load
- low latency read paths

### Real-time (on demand)
Sometimes you need real-time computation:
- brand new users (no precomputed matches yet)
- rapidly changing preferences
- debugging / experimentation

`GET /matches/me?realtime=true` computes matches on demand using the same pipeline.
Optionally, `persist=true` can store those results idempotently.

## 7) Feedback loop + adaptive scoring

Status updates (`accept` / `reject`) are treated as **implicit feedback signals**.
On a status update, the system:
- records a `match_feedback` row with a snapshot of component scores
- updates per-user weights in `user_match_weights` via a stable heuristic:
  - on accept: nudge weight toward the strongest component for that match
  - on reject: nudge weight away from the strongest component
  - clamp + renormalize weights

This is “ML thinking” without requiring a full ML pipeline on day one.

## 8) Scalability notes (1M trips)

Key scaling levers already present or enabled by the design:

- **Candidate prefiltering** (critical): keeps scoring away from O(N) scans.
- **Short-TTL caching** for hot endpoints (e.g. `GET /matches/me`).
- **Graph score caching**: Neo4j traversal is cached by trip-pair in Redis.
- **Batch compute**: compute on write (trip create/update) rather than on every read.

If trip volume grows dramatically, the next steps are:
- add composite DB indexes (e.g. `(location_id, status, start_date, end_date)`)
- shard candidate retrieval by location/region
- queue batch recompute jobs per location
- store “top-K per trip” materializations and update incrementally

## 9) Roadmap extensions

- Add diversity-aware re-ranking (MMR-like) so the top list isn’t repetitive.
- Add explicit preference controls (budget sensitivity slider) mapped into weights.
- Replace heuristic weight updates with logistic regression/bandits trained from feedback.
- Expand explainability to show score deltas vs median match.


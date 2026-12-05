# Men's Big Five and World Cup pipeline

The next free-only batch supersedes the earlier cloud-deployment suggestion.
See [zero-cost deployment, verified access restrictions and catalog previews](ZERO_COST_DEPLOYMENT.md).
The read-only Actions workflow remains inactive and provider delivery disabled.

Status on 5 December 2026: **PARTIALLY COMPLETE**. Integrated source and offline
workflows exist; broad real rosters, approved feed delivery and an autonomous
cloud deployment have not been demonstrated. Passing tests do not establish
football coverage, subscription access or publication rights.

## Active scope

| Candidate provider ID | Competition | Country/region | Team category | Provider season tokens |
| --- | --- | --- | --- | --- |
| 39 | Premier League | England | Senior men's clubs | 2026 |
| 140 | La Liga | Spain | Senior men's clubs | 2026 |
| 78 | Bundesliga | Germany | Senior men's clubs | 2026 |
| 135 | Serie A | Italy | Senior men's clubs | 2026 |
| 61 | Ligue 1 | France | Senior men's clubs | 2026 |
| 1 | FIFA Men's World Cup | World | Senior men's national teams | 2022, 2026 |

These are request targets, not new internal competition documents or mappings.
The existing reviewed La Liga mapping remains; the Copa del Rey, Friendlies Clubs
and Super Cup mappings remain intact outside the active feed. Other competitions,
women's/youth/reserve competitions, qualifiers and Club World Cup are excluded.
World Cup editions are historical; they are not included in live polling or
shown as upcoming/live. A season token does not restrict kickoff calendar year.

## Actual live verification in this batch

The owner approved a maximum of six read-only `/leagues?id=...` requests.
Exactly six were attempted, all HTTP 200. All six returned the expected ID/name/
country/type. All seven requested competition/season combinations were listed,
with advertised coverage for players, standings, events, lineups and statistics.
Only aggregate verification results are documented here; response datasets, dates,
coverage snapshots and account details were not saved.

- Competition identities inspected successfully: **6** (five domestic leagues
  and World Cup).
- Requested season entries listed: **7**. Listing is **not** a successful
  fixtures/players/standings access test; account-specific access remains UNKNOWN.
- Newly discovered teams: **0**; newly discovered players: **0**.
- Fixtures fetched or access-tested in this batch: **0**.
- Production identity/match writes and imports: **0**.
- API requests used: **6/6**; no retry, fallback or additional endpoint request.
- Men's senior classification is separately REVIEW REQUIRED in the inspection:
  `/leagues` does not provide a universal gender/classification proof. A reviewed
  independent reference must accompany activation, not just a matching label.

The repository's earlier five prepared players and five prepared clubs were
preserved. Their current cloud contents were not re-counted. The previous
historical head-to-head experiment does not establish access to this new scope.

## Reusable services

`football_scope.py` defines candidate selection and evidence checks.
`football_provider.py` supplies one server-only client for all callers, using the
existing `.env` reader and redirect protection. The key never enters SwiftUI.
Responses are bounded in memory, errors are safe, HTTP failures count as attempts,
and the client performs no automatic retries or pagination. Daily/per-minute
configured ceilings and provider remaining headers constrain every request.

`football_identity_sync.py` connects:

1. Reviewed competition/season → bounded `/teams` or paginated `/players` listing.
2. Explicitly reviewed references → cached direct Wikidata entity retrieval.
3. English labels/aliases, birth dates, nationality/country and club/national
   classification → separate verified provider mappings, never name-only guesses.
4. Existing six-field CC0 records → incremental CREATE/UPDATE/NO CHANGE plans.
5. Explicitly confirmed atomic import → server read-back and actual write counts.

No current affiliation or full roster count is inferred from a season listing.
Unknown, missing, ambiguous or conflicting identities require review. Checkpoints
carry query metadata, IDs and hashes, not provider records. A durable advancing
checkpoint requires an `on_page` consumer to acknowledge processing first; failed
pages are retried manually rather than skipped. Consumers must be idempotent if
they crash between completing a page and saving its acknowledgment. A changed
provider page count requires restarting the traversal; roster pagination is not
a transactional snapshot of a changing external service.

`prepare_discovery_batch` reuses existing Wikidata helpers and builds reviewed
mapping/CC0 plans for each discovered tranche. Supply reviewed references and a
bounded entity getter; it does not invent references or silently run searches.
Unknown mappings remain unready. `shortName` is application-defined, not a
Wikidata claim. England/UK distinctions retain the existing explicit check.

`FootballDataService` in `football_feed.py` reuses the existing fixture converter,
competition catalog and team/schema validators. It separates internal and external
IDs, validates club/national participants, preserves UTC/nulls and period scores,
and exposes explicit fixture, event, lineup/statistics and standings methods.
There is no automatic expensive detail fan-out. Fixtures/details require complete
responses; unknown extra pages are rejected. Optional details return availability
and review issues, not invented zeros or rosters. Statistics/lineups/standings are
transient DTOs, not new persisted collections or a verified Swift screen contract.

Provider events use the existing event schema and retain `source=API-Football`
only under a real-source API-Football match. Player identity may remain null with
an explicit mapping issue. Repeated snapshots have deterministic event keys;
indistinguishable duplicate events require review. Changed/removing event snapshots
are withheld for review instead of manufacturing duplicate goals. The existing
event model does not yet express both substitution participants or VAR retraction
history. No score is calculated from events. Highlights remain metadata-only.

## Live engine and deployment boundary

`LiveMatchEngine.tick()` makes at most one call and returns a next-refresh time;
it never launches a loop. Discovery is limited to five domestic leagues. Alternate
ticks reconcile tracked fixture IDs in rotating blocks of at most 20, allowing a
match to receive its final result after leaving the live list. Unexpected leagues/
IDs, terminal-status regressions, missing fixtures or partial conversions require
review. A missing old fixture cannot starve discovery of new fixtures.

Successful changes and unchanged snapshots are distinguished. The last successful
refresh is the last successful **batch**, not proof every retained fixture was
updated. Missing tracked fixtures remain stale rather than being guessed finished.
Idle/error polling backs off; daily budget remaining also slows the live cadence.
Initial defaults are 100 calls/day and 10/minute, not a promise of the account's
actual plan. These ceilings cover a single shared worker; all other usage must be
accounted for too. Exhausted provider counters are not automatically reset based
on an assumed account reset time; inspect/reconcile the account ledger before
reinitializing it.

`football_refresh_job.run_scheduled_refresh` is a disabled-by-default adapter for
a future authenticated Cloud Run Job or equivalent scheduler. Activation requires:

- Independently reviewed scope, team kinds and identity/competition mappings.
- Recorded usage rights and an approved idempotent delivery callback.
- An exclusive durable account-wide quota ledger. Its pre-request hook must save
  reservations before HTTP so crashes do not refund attempted requests.
- A deployment-owned mechanism to restore permitted engine state/freshness across
  runs. The current engine cache is in memory; it is not cross-process storage.
- A reviewed runtime, secret binding, scheduler identity, deployment configuration,
  data-delivery contract and production monitoring.

The adapter restores unsynchronized engine state on failed delivery or final
ledger save while retaining spent quota. Partial/stale batches are not delivered.
The repository intentionally provides no activated trigger, production ledger,
provider-data writer or deployed delivery pathway. **Autonomous live updates are
not operational.** Nothing in this batch installs or enables a cloud service.

## Safe manual commands

Offline scope listing (no key read, no requests):

```powershell
python -B Backend/preview_football_scope.py
```

Explicit competition inspection (consumes up to six additional calls if rerun):

```powershell
python -B Backend/preview_football_scope.py --verify-competitions --max-requests 6
```

CC0-only server-read preview, only when deliberately run by the developer:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/teams_prepared.json
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/players_prepared.json
```

Appending `--apply` additionally requires exact `YES`. Each input chunk contains
1–100 fully validated records and is atomic. It rechecks all document versions,
skips unchanged records, uses merge writes and verifies read-back. Resume later
chunks by previewing again; no automatic chunk loop or production import ran.
This uses existing Admin ADC outside the repository. Admin bypasses client rules;
the native app continues to use Firebase Auth and UID-scoped rules.
Unsupported unrelated SDK value types in snapshot hashes fail closed for review.

## iOS integration and remaining limitations

The native architecture remains direct Firebase Swift SDK access. Home/Library
now filter active scope before joins, with competition/edition selectors over
loaded pages and honest mapping/data-unavailable states. Excluded mappings remain
available for existing saved/detail routes. No API key, fake match fallback,
provider permission bypass or replacement REST server was added.

Only La Liga presently has an existing reviewed mapping in the active set. New
internal competition/season mappings, broad reviewed team/player references and
approved real feed delivery still need completion. New standings/statistics/
lineups screens are not wired to live data. Authentication, favorites, watchlists,
settings and highlight restrictions were preserved; no rules/indexes were changed
or deployed. A provider ID in a selector is not proof of men's classification or
licensed content: the authorized ingestion boundary must enforce those reviews.

The [provider terms](https://www.api-football.com/terms) permit application projects
but do not themselves grant publication licenses, restrict data resale, and place
third-party rights clearance on the developer. They do not establish our intended
storage/redistribution rights. Review the actual plan, intended caching, display
and redistribution with the relevant rights holders before enabling delivery.
The [API documentation](https://www.api-football.com/documentation_v3) says coverage
flags are not guarantees of complete data. Wikidata CC0 identity fields remain
separate from provider-controlled feeds and media.

## Executed validation

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
```

- Backend: **414 tests, OK** (311 baseline; 103 added).
- Rules emulator: **24 tests passed**, synthetic loopback `demo-matchlens` only.
- Swift: **19 app files parsed**; **128 model, 63 project, 23 form and 23 replay**
  offline checks passed.
- Native Xcode/Firebase SDK type-checking, simulator and device build: **not run**;
  Xcode is unavailable on Windows. The source commit is not a native-build claim.
- Exactly six approved API-Football competition requests; no team/player/fixture
  request, provider dataset persistence or production Firebase operation.

Python 3.10 still emits Google-library support warnings; plan a separately tested
interpreter update. No extra runtime dependencies were introduced.

# Zero-cost catalog and read-only Actions handoff

Follow-up on 5 December 2026: see [catalog import repair and expanded real CC0
coverage](CATALOG_IMPORT_REPAIR.md) for the later 47-record catalog, actual
read-only Firestore previews and five additional authorized provider checks.
The original batch results below are retained as history; scheduling and
production delivery remain disabled.

Status: **PARTIALLY COMPLETE**. No billing was enabled, no production data was
changed, no workflow was pushed/activated, and no autonomous score delivery is
claimed. This replaces the earlier optional Cloud Run/Cloud Functions proposal.

## Actual checks in this batch

| Check | Result |
| --- | --- |
| API subscription | Active Free; provider reports 100 requests/day |
| Verification budget | 3 HTTP attempts of 10 allowed; conservatively charged to the local ledger |
| Competition lookup | La Liga metadata accessible; previous six identity checks preserved |
| Current domestic season | 2026 fixture access denied by subscription, despite HTTP 200 |
| Remaining API checks | Stopped immediately; live/events/standings/statistics/players/teams not access-tested |
| New CC0 identities | Arsenal F.C. Q9617; Bukayo Saka Q59306386 |
| Current/full-season relationships | REVIEW REQUIRED; missing qualified bounds are not filled in |
| Actual new production imports | 0; cloud duplicate/presence checks not performed |
| Repository | abrar-arif-fahim/MatchLens-iOS verified public; Actions enabled |
| GitHub usage | December 2026 usage response contained zero Actions usage rows |
| Account billing budgets | Read endpoint returned 404; not verified and not modified |
| Firebase plan/actual usage | Not remotely inspected: local Admin ADC was unavailable |

The provider restriction stopped all subsequent requests: no automatic retry,
season fallback, plan purchase or alternative account was attempted. Historical
World Cup and other endpoint availability remain unconfirmed in this batch. The
three attempts include `/status`; provider accounting for that endpoint can differ
from this conservative local attempt counter. No provider response was persisted.

## Implemented code

- `discover_football_catalog.py`: paced/cached Wikidata EntityData + SPARQL
  discovery, lexical Q-ID pagination, query-scoped resume checkpoints, reviewed
  league/edition identity, club/national classification, male human football-player
  checks, and exact existing CC0 player/team contracts. Missing claims fail review.
- Relationship evidence is separate from durable identity fields. P118/P54
  qualifiers must establish overlap with an explicit caller-selected date interval;
  an interval is not a verified competition calendar. Unqualified claims never
  become current affiliations. National participants require the selected edition's
  P1923 evidence; broad men's World Cup catalog discovery is not yet demonstrated.
- `football_quota_ledger.py`: atomic/fsynced local files with exclusive locks,
  and GitHub Contents API SHA compare-and-swap leases on a dedicated state branch.
  Reservations are saved before HTTP. Corruption/missing state fails closed.
  Known earlier metadata schemas migrate without discarding spent calls or halts.
- Default budget: 60/day, 5/minute. Provider remaining and account-limit headers
  also reserve manual headroom (e.g. 40 of a 100/day plan), accounting for visible
  usage by other clients. Concurrent external callers cannot be fully controlled;
  all MatchLens automation must share the same ledger. A hard daily cap remains.
- Direct API-Sports UTC-midnight quota renewal is separate from persistent access
  restrictions. Halts survive restart/midnight. Never delete/reset the ledger to
  bypass denied access or restore spent calls. Local stale locks require manual
  review rather than automatic lock stealing.
- `verify_free_football_access.py`: explicit bounded subscription/access inspection,
  safe subscription projection (no account identity), durable local quota, and
  immediate stop on quota/access failures. Default execution is offline.
- `run_free_football_sync.py`: one guarded, read-only tick using the existing live
  engine. Cross-run hashes prevent duplicate change counts; tracked IDs permit
  final-status reconciliation. Only operational IDs, hashes, quotas and freshness
  metadata persist. Scores, events and provider responses stay in memory.
- Swift match cards/Home/details/analysis display optional `lastSyncedAtUtc`,
  unknown/stale/future-clock states and "Provider reported in progress". Kickoff
  and client fetch time are never invented as synchronization timestamps. Labels
  refresh locally without API calls. Authentication and saved/private data remain
  unchanged; unapproved statistics and highlight playback stay unavailable.

Only a completed authorized delivery could set a match's `lastSyncedAtUtc`.
The worker records last successful **refresh**, not last successful **delivery**;
`lastSuccessfulSyncUtc` remains null while delivery is disabled. A successful
read-only workflow will not populate Firebase or make the iOS app live.

## Review the new identities locally

Local generated, uncommitted CC0 preview files are under `.build/`:

- `catalog_cc0_preview.json`: verified identities plus separate relationship review.
- `cc0_teams_prepared.json` and `cc0_players_prepared.json`: exact importer schemas.

Both passed local validation with CREATE:1 against empty local snapshots. This is
not a server preview and does not prove that the documents are absent from cloud.
Names are verified English labels; shortName uses the same label as an explicitly
application-defined display fallback, not an invented official abbreviation.

After configuring existing ADC in your own PowerShell terminal, manually preview:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input .build/cc0_teams_prepared.json
python -B Backend/sync_wikidata_identities.py --kind players --input .build/cc0_players_prepared.json
```

These commands read Firestore only. Review their actual differences and approve
before using the existing `--apply`/exact-YES mechanism. No import was run here.
The local preview files are not included in the source commit or Mac clone.

Wikidata scope discovery commands:

```powershell
python -B Backend/discover_football_catalog.py
python -B Backend/discover_football_catalog.py --discover --search-competition "Premier League" --max-requests 1
```

Search returns candidates, not approved mappings. For traversal, provide a reviewed
`--reference` JSON with scope, competitionWikidataId, expectedCompetitionName,
gender=men, level=senior, evidence, and optional explicitly selected startDate/
endDate. Supported scope keys are premierLeague/laLiga/bundesliga/serieA/ligue1/
worldCup2022/worldCup2026. `--kind players` additionally requires `--team-id`.
Use `--output` for the CC0 evidence bundle, `--checkpoint` to resume its acknowledged
page, and `--prepared-output` for importer-ready identities. Review each output
before importing. Full coverage, complete rosters and seasonal membership are not
inferred from successful page traversal.

## Actions configuration and exact manual activation boundary

**Do not enable it today:** current-season access, provider publication rights,
reviewed complete registries and approved delivery remain unresolved.

1. Review this source commit. Push only when you approve; nothing was pushed here.
   Keep the repository public and use only the workflow's standard `ubuntu-latest`
   runner. Private repositories are rejected even if they have included minutes.
   Confirm Billing & licensing / Actions usage and that no paid add-ons/overages
   are enabled. No card or billing account is needed for this supported public
   standard-runner configuration.
2. Confirm Firebase Console still shows Spark. Inspect Firestore Usage and the
   existing rules/indexes before any separately approved import. Never link a
   billing account or enable Functions, Scheduler, TTL, backups or other paid
   resources to work around this pipeline's limitations.
3. Resolve Free-plan access without upgrading. A further historical-season test
   requires your explicit review of the existing accessRestriction halt, preserving
   spent reservations and provider limits. Do not initialize a new empty ledger or
   automatically fall back to another season/account. If the Free plan cannot
   supply current fixtures, keep current live features disabled and use CC0 catalog
   browsing and separately confirmed permitted history instead.
4. Once rights/access are established, prepare `Backend/input/free_sync_reviewed.json`
   with exactly `scopeReviews`, `teamMappings`, `teamKinds`, `teamsFile`,
   `competitionCatalog`, `rightsEvidence`. Use the reviewed formats in the existing
   identity/scope modules, real CC0 files and verified competition mappings. No
   placeholder approval file is supplied. Missing/unreviewed config stops the job.
5. In GitHub, create branch `matchlens-sync-state` through the UI and add
   `quota/state.json` using a reviewed copy of your existing validated quota ledger.
   Preserve current attempts and halts; never copy `.env` or private credentials.
   The job refuses missing state. Ledger updates stay on this branch, not main.
6. Under Settings > Secrets and variables > Actions, add secret `API_FOOTBALL_KEY`.
   Use the built-in short-lived `GITHUB_TOKEN` for quota metadata; no Firebase Admin
   credential is requested by this read-only workflow. Its contents-write scope is
   necessary for CAS, not permission to change source code in the runner.
7. After your explicit approval and all guards above pass, set repository variables
   `MATCHLENS_ZERO_COST_VERIFIED=true` and `MATCHLENS_SYNC_ENABLED=true`. Manually run
   the workflow with input `confirmation=RUN_READ_ONLY`. Verify counters, safe
   output, lastSuccessfulRefreshUtc and unchanged Firebase data. This run still
   does not publish provider data.
8. Only after separately approving scheduling, uncomment the provided cron and
   review/push that change: `17 */2 * * *` (12 planned ticks/day, one football
   request/tick). Confirm an actual schedule-triggered run before calling it
   operational. Set `MATCHLENS_SYNC_ENABLED=false` or disable the workflow as the
   kill switch. Runs can be delayed, dropped or disabled after inactivity.

The workflow has no active schedule, no pull-request trigger, one non-cancelling
concurrency group, pinned official checkout/setup actions, five-minute timeout,
no cache/artifact uploads and no Firebase/GCP credentials or deployment steps.
No production delivery implementation is enabled: that remains a separate rights-
and security-reviewed task even after a read-only refresh succeeds.

## Free limits and rights

[GitHub documents standard hosted runners as free for public repositories](https://docs.github.com/en/actions/concepts/billing-and-usage).
This does not justify paid/larger/private runners or unlimited arbitrary workloads.
[Scheduling is best effort](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows),
not an uninterrupted real-time scoring service.

For Standard Firestore, [the free quota](https://firebase.google.com/docs/firestore/quotas)
includes 1 GiB stored data, 50,000 document reads/day, 20,000 writes/day and
20,000 deletes/day, with Firebase's documented reset period. Actual usage was not
available here; do not infer remaining quota from offline tests. Spark quota
failures must surface clearly rather than triggering a billing upgrade.

[Wikidata structured data is CC0](https://www.wikidata.org/wiki/Wikidata:Licensing).
This does not license photos, external videos or API-Football feeds. The
[provider terms](https://www.api-football.com/terms) place necessary publication
permissions on the developer. Subscription access alone is not rights approval.

## Executed validation

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
```

461 backend tests **OK** (414 baseline); 24 emulator security tests passed on
loopback demo data only; all 19 Swift files parsed; 157 model, 63 project,
23 form and 23 replay checks passed. Workflow YAML parsed with inactive schedule
and correct runner/event checks. Actual GitHub execution/deployment and Xcode/
simulator/device build were **not run**. Xcode is unavailable on Windows.
Python 3.10 Google-library support warnings remain; no new runtime packages were
introduced and no billing/production operations were performed.

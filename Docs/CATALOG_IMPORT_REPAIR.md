# CC0 catalog expansion and import repair — 5 December 2026

Follow-up: [the 6 December expansion](CATALOG_EXPANSION.md) verifies the completed
27-team/20-player import, adds larger quality-filtered approval batches and records
the source-position issues. The earlier batch below is retained as history.

## Why the original previews failed

Both `.build/cc0_teams_prepared.json` and `.build/cc0_players_prepared.json`
exist in this checkout and validate: one Arsenal record and one Bukayo Saka
record. These exact importer contracts do not require a `schemaVersion` field.
Unresolved season/roster relationships are separate and do not invalidate an
identity-only import. No stale-data error was reproduced.

The reproduced failure was missing `GOOGLE_APPLICATION_CREDENTIALS` in the
terminal environment. The earlier broad exception handler hid this cause.
`GoogleService-Info.plist` is the iOS client configuration, not an Admin key.
An existing service-account JSON in the previously supplied Downloads location
was found outside the repository. Its project matches the iOS configuration.
With that credential set temporarily for the subprocess, both original commands
completed real Firestore read-only previews: CREATE 1 each. No writes occurred.
This establishes the current cause; it cannot reconstruct an unseen past shell.

The importer now reports input-file, JSON, credential, wrong-project, validation,
permission, connectivity and conflict failures separately. It checks the iOS,
credential and initialized Firestore project before document reads. It compares
input hashes before confirmation and preserves existing document-version and
transaction checks. Keys, paths and raw credential errors are never displayed.

`.build/` is deliberately ignored and will not transfer to a Mac clone. Durable
reviewed CC0 batches are now in `Backend/output/catalog/` instead.

## Discovery and evidence

`Backend/prepare_catalog_batch.py` reuses the existing team/player validators,
geographic rules, identity contracts and relationship logic. It makes no Firebase
or API-Football calls. Candidate names in `Backend/input/catalog_candidates.json`
are search hints, not asserted identities or rosters. No new Q-ID is hardcoded.

The pipeline uses paced official Wikidata entity lookups, small title batches,
bounded candidate searches and acknowledged query pages. SPARQL throttling can
be avoided with the entity-API candidate mode while retaining every identity
check. League IDs can also be inspected from a club's actual P118 statements.
A matching title alone cannot approve a place, wine, women's/reserve side or
unrelated sport. Ambiguous identities remain outside the import files.

Historical P54 affiliations must inspect all non-deprecated ranks and dates.
The shared geographic helper's default current/preferred-statement behavior
previously hid legitimate historical links when a different preferred team was
present. The catalog explicitly requests all ranks for this purpose; it never
turns a historical link into a current roster.

Existing application abbreviations (BAR/RMA/MCI/LIV/BAY) are preserved from the
validated local team file. New teams use their verified English label as an
application display fallback, not an invented official abbreviation. P27 is
Wikidata citizenship; multiple values remain separated by semicolons and must
not be confused with a player's sporting national-team eligibility.

`catalog_checkpoint.json` holds CC0 identities, reviewed competition references,
acknowledged progress and separate relationship evidence. The larger entity
cache stays ignored under `.build/`. HTTP 429 stops the run; no automatic retry
occurs. After the provider's cooling-off period, a manually resumed run retains
prior identities. `--refresh` rechecks source claims and quarantines changes
instead of silently replacing previously prepared identity facts.

Example bounded discovery (network requests only when explicitly requested):

```powershell
python -B Backend/prepare_catalog_batch.py --discover --candidates Backend/input/catalog_candidates.json --title-batch --max-requests 25
```

There is no claim of complete league coverage, current first-division membership,
current rosters or a complete World Cup catalog. Exact edition participation is
verified only when P1923 evidence exists for that specific edition. Other national
profiles remain valid identities with their edition relationship under review.

## Actual prepared records and server preview

The saved batches contain **27 teams (16 clubs and 11 senior men's national
teams)** and **20 players**. This expands the approved candidate pool; the
database itself remains unchanged. The actual Admin preview verified that the
credential project, iOS configuration and Firestore client target agree.

| Batch | Validated | CREATE | UPDATE | NO CHANGE | Duplicates | Invalid in prepared batch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Teams | 27 | 22 | 0 | 5 | 0 | 0 |
| Players | 20 | 15 | 0 | 5 | 0 | 0 |
| Total | 47 | 37 | 0 | 10 | 0 | 0 |

All ten original player/team documents match their selected managed fields and
are preserved. The CREATE-only approval files contain **22 teams and 15 players**.
`firestore_preview.json` records the UTC check time, input hashes, operation counts
and changed-field names. No private server documents or provider responses are
saved in it. A future import must still read and compare current server data.

`manual_review.json` identifies **five excluded candidates**: Juventus FC, Inter
Milan, AC Milan, SSC Napoli and Gavi. The Italian clubs' actual P118 links point
to Q15804, whose retrieved response has no English label; the existing English
identity contract was not bypassed. Gavi's title/search did not yield a uniquely
validated matching footballer. These are review failures, not proof the people
or clubs do not exist. **44 relationship records remain unresolved**, and four
specific 2022 World Cup participation relationships have P1923 evidence.
No 2026 participation roster or complete league-season membership was verified.

**Actual production records imported: 0.** No apply command was run.

## Credentials and controlled imports

Use the existing Admin JSON outside the repository. For this Windows checkout,
this selects a single existing Downloads candidate without printing its contents:

```powershell
$adminFiles = @(Get-ChildItem -LiteralPath "$HOME\Downloads" -File -Filter '*firebase-adminsdk*.json')
if ($adminFiles.Count -ne 1) { throw 'Choose the existing service-account JSON explicitly; do not use the iOS plist.' }
$env:GOOGLE_APPLICATION_CREDENTIALS = $adminFiles[0].FullName
```

The importer independently checks the selected credential's project. Do not copy
Admin credentials into Git or the iOS application. A new PowerShell terminal may
need its environment variable set again. On a Mac, configure the existing secure
Admin credential location separately from the checked-in iOS plist.

Preview the complete validated identity batches:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/catalog/teams_prepared.json
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/catalog/players_prepared.json
```

The read-only evidence report records operation/field names, not raw server
documents. Existing records needing updates are held for manual review. The
separate `*_create_prepared.json` files contain only records missing at preview
time. Future imports must still perform a fresh preview and confirmation:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/catalog/teams_create_prepared.json --apply
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/catalog/players_create_prepared.json --apply
```

Run these only after approving the displayed operations, then type exactly
`YES`. If a fresh preview shows UPDATE, cancel and review it. The importer detects
changed input and server versions, writes only managed fields with merge, and
reads back the result. No `--apply` command was executed for this batch.

## Free match data assessment

Exactly five further API-Football requests were made with the owner's explicit
authorization. Subscription and La Liga checks passed; season 2024 returned
7 fixture rows, the live endpoint returned 3 rows, and teams returned 20 rows.
All five HTTP statuses were 200. No provider responses were saved, published,
imported or turned into a persistent mapping. A live response count is not proof
that each row has been independently mapped or approved for delivery.

The [provider's current guide](https://www.api-football.com/news/post/how-to-get-all-data-from-a-league-with-api-football)
describes the Free historical season window as year-minus-four through
year-minus-two: 2022–2024 in 2026. This explains the earlier season-2026 fixture
restriction. It does not establish that the separate live endpoint is universally
blocked. The explicit `--review-restriction` flag enables a newly authorized
access assessment without resetting spent quota or provider limits. Manual-review
halts still cannot be cleared with it; scheduling remains disabled.

| Source | Free capability | Permissions and remaining checks |
| --- | --- | --- |
| API-Football | Observed 100/day Free account; historical La Liga 2024 and live endpoint accessible in this check | Current-season historical endpoint restricted; full competition/season coverage and publication rights remain unresolved. |
| football-data.org | [Free tier](https://www.football-data.org/pricing): fixtures, tables and delayed scores/schedules, 10 calls/minute. [Coverage](https://www.football-data.org/coverage) lists the Big Five and World Cup. | Registration/token and attribution required by [terms](https://www.football-data.org/client/register). Live scores cost money. Exact free historical editions, delay, permanent Firestore storage and redistribution need confirmation before integration. No account or adapter created. |
| OpenLigaDB | Community fixtures/results, [currently no API registration](https://www.openligadb.de/en/terms-of-use); central live polling recommended at 30–60 seconds per league | [ODbL 1.0](https://www.openligadb.de/en/license) permits reuse with attribution and applicable database share-alike obligations. Coverage is community/season dependent, not verified complete for our scope; no timeliness guarantee. Images/trademarks have separate rights. No integration performed. |

The existing converter understands API-Football, so a different provider needs a
reviewed adapter and identity mappings. No alternative has been integrated without
verified scope and reuse terms. Public display permission is separate from API
access; user approval and applicable rights checks precede provider persistence.

Firebase Spark, no paid services and inactive GitHub Actions scheduling remain
unchanged. Live delivery still needs reviewed provider rights, verified coverage,
mapping completion and approved delivery configuration. No Firebase plan upgrade,
Firestore/rules write, deployment or scheduler activation occurred.

## Validation

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
```

Offline tests cover missing/invalid inputs, duplicate fields, absent and incorrect
credentials, project mismatch, changed input, acknowledged resume, rate limits,
changed-source quarantine, historical affiliations, missing labels, optional
claims and quota-preserving explicit access review. No unit test makes a network
request. Swift checks use fictional local fixtures; Xcode is unavailable on Windows.
Python 3.10 Google SDK support warnings remain; upgrading the development runtime
is still recommended before further deployment work.

Executed for this batch: **485 backend tests, OK**; **24 emulator tests, pass 24 /
fail 0**; **19 Swift application files parsed**; standalone model (157), project
structure (63), form validation (23) and replay (23) assertions passed. Native
Xcode compilation, simulator and device execution were not performed.

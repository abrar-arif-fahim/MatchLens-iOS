# Real CC0 catalog expansion — 6 December 2026

Status: expanded identity preparation is complete for this bounded batch. Broad
current-season coverage and independently corroborated rosters remain incomplete.
No production changes, paid-provider requests, deployments or pushes occurred.

## Actual database verification

Admin read-only verification against the project matching the iOS configuration
confirmed **27 team documents and 20 player documents**. All 47 target documents
match the original prepared managed fields, including the original ten records.
The final recheck is recorded in `Backend/output/catalog_expansion/import_verification.json`.
Unrelated server fields were not exported or modified.

## Prepared identities and actual preview

| Kind | Prepared | CREATE | UPDATE | NO CHANGE |
| --- | ---: | ---: | ---: | ---: |
| Teams | 114 | 87 | 0 | 27 |
| Players | 98 | 84 | 0 | 14 |

There are **80 club identities and 34 senior national-team identities**. Source
claims establish their identities; this does not assert that every club currently
plays in the selected league or that every national team qualified for an edition.
The 171 CREATE records are in separate approval files of at most 100 records.
Six existing players are held for position review and excluded from this newer
preview, which explains the 14 unchanged players rather than 20. They remain in
Firestore and decode with display fallbacks. After approved imports, assuming no
concurrent changes, collection totals would be **114 teams and 104 players**.

Output IDs are unique. The final edition pass encountered 12 already known
identities and deduplicated them; no duplicate Firestore records were proposed.
`manual_review.json` contains **29 review entries**, including source quality,
ambiguous names, missing essential claims and country/scope inconsistencies.
Review entries are not a count of distinct people. None enters the CREATE files.
AS Monaco, for example, needs explicit review of club domicile versus competition
country; the current conservative country rule was not silently bypassed.

The original `Backend/output/catalog/` snapshot is preserved as import history.
Use the new filtered files for future imports. Its old full player file contains
values the new semantic guard intentionally refuses to re-import.

## Quality fixes and remaining corrections

- A fresh two-request Wikidata check still returns Kevin De Bruyne P413 → Q23806,
  labeled `10` and described as a natural number. The pipeline now holds it instead
  of treating any nonempty label as a suitable football position. Evidence is in
  `source_position_check.json`.
- `wing half` and `centerhalf` are retained in raw evidence but held for modern-role
  presentation review. Unknown labels are not assumed false; they are outside the
  reviewed display vocabulary. No attacking-midfielder/winger replacement is guessed.
- `quality_review.json` identifies the six legacy position cases, their source
  entity IDs and display fallbacks. A null proposed correction means **no verified
  replacement**, not a null field ready for Firestore. Correction writes ready: **0**.
- The suspicious canonical label `Andrcu Onana` matched the expected name only
  through an alias. Its Q-ID and source label remain in evidence, but the proposed
  import is held for manual label review. The label was not rewritten automatically.
- The existing `nationality` field carries Wikidata P27 citizenship claims. It is
  not sporting-nationality or eligibility proof. Multiple citizenships and sovereign
  names such as United Kingdom/Kingdom of the Netherlands remain unchanged.
- English labels take precedence. Explicit language-neutral `mul` proper-name
  labels are accepted as source labels, without invented translations. This
  resolves the previous missing-label blocker for Serie A.
- UTF-8 CLI output prevents Windows console crashes on names such as İlkay Gündoğan.
  The first discovery pass stopped during name printing; earlier identities were
  checkpointed. Resume reused cached CC0 entities. Cache warming now targets the
  requested identities rather than every retained taxonomy node.

The position check is a conservative reviewed vocabulary, not a complete football
ontology or independent verification of every Wikidata claim.

## Seasons and historical affiliations

The selected domestic editions are explicitly **2026–27**, with World Cup editions
2022 and 2026 kept separate. `catalog_seasons.py` checks exact edition names,
classification, parent league P3450 and explicit P1923 participants.

- Wikidata provides checked participant claims for La Liga (20), Bundesliga (18)
  and Ligue 1 (18). Their identities still pass the ordinary club validators.
- The inspected Premier League and Serie A editions lack usable P1923 participants.
- Only four 2022 World Cup participants are present in the inspected source claims;
  this is not a complete 32-team catalog. The 2026 edition classification needs review.

`season_participation.json` records these source checks and gaps. They have not been
independently corroborated against sporting-authority season lists. Generic P118
league affiliation is never substituted for edition participation. No membership
fields are written into the six-field identity documents.

All non-deprecated participant ranks are inspected: a preferred-ranked subset
must not hide other participants. `affiliation_evidence.json` preserves **313 P54
claim records** linking prepared players to validated teams. Raw source times,
date precision and statement IDs are retained where supplied; year-only dates
remain uncertain rather than becoming January 1. Historical or unqualified P54
statements are never called current/full-season rosters.

## Commands

Use the existing secure `GOOGLE_APPLICATION_CREDENTIALS` terminal configuration.
The Admin key remains ignored and untracked; it is not the iOS client plist.

Local quality audit and explicit read-only server preview:

```powershell
python -B Backend/audit_catalog_quality.py
python -B Backend/preview_catalog_expansion.py --input Backend/output/catalog_expansion --preview
```

For **manual approval only**, review each fresh preview, expect CREATE only and
cancel if UPDATE appears:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/catalog_expansion/imports/teams_create_001.json --apply
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/catalog_expansion/imports/players_create_001.json --apply
```

Each command requires exactly `YES`, checks input changes and server versions,
commits one collection atomically, preserves unrelated fields and verifies read-back.
The two collections are separate transactions. No apply command was executed here.

Future bounded CC0 discovery uses the existing checkpoint and verification code:

```powershell
python -B Backend/prepare_catalog_batch.py --discover --candidates Backend/input/catalog_expansion_candidates.json --title-batch --output Backend/output/catalog_expansion --max-requests 25
python -B Backend/catalog_seasons.py --discover --input Backend/output/catalog_expansion --max-requests 20
```

These commands make Wikidata requests only when explicitly invoked. Stop on 429,
respect the cooling-off period, and retain checkpoints. Resolving held claims,
reviewing cross-border clubs and corroborating missing season lists are the next
steps. Complete current rosters, provider mappings and permitted live delivery
remain separate work. No API-Football requests or billing upgrades were used.

## Native app and executed tests

`PlayerRecord` retains original fields and computes a display-safe position.
Player profiles label citizenship explicitly; error states do not simultaneously
claim there were no search matches. Existing navigation, theme and loaded-page
search/pagination behavior are preserved. No new dependency or REST service exists.

Executed **498 backend tests, OK**; **24 local emulator security tests passed**;
all **19 Swift app files parsed**; model (157), project (63), form (23) and replay
(23) checks passed. The new offline catalog contract test decoded actual public
Firestore read-back data and every prepared/approval row: 228 team and 202 player
decoding operations across files, with no Firebase calls from the test.

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
```

Xcode/SDK type-checking, simulator UI interaction, client authorization and physical
device testing remain pending on a Mac. Windows Foundation checks do not prove an
iOS build or end-to-end readiness. Python 3.10 Google SDK support warnings remain.

# Final catalog audit and manual import preparation — 6 December 2026

## Actual database and read-only previews

The existing Admin credential, iOS configuration and Firestore client target the
same project. Two bounded read-only collection checks confirmed **27 teams and
104 players**. All 131 managed documents matched the initial audit snapshot on
the final recheck. The original 84-player import file matches all 84 imported
documents. No affiliation fields were found in either collection.

| Reviewed input | CREATE | UPDATE | NO CHANGE |
| --- | ---: | ---: | ---: |
| New team identity batch (87) | 87 | 0 | 0 |
| Reviewed Kimmich correction (1) | 0 | 1 | 0 |
| Original 84-player import history | 0 | 0 | 84 |
| Existing team snapshot | 0 | 0 | 27 |

Both proposed-input CLI previews were actually executed without `--apply`.
`Backend/output/catalog_final_review/firestore_preview.json` records the final
server comparison. Counts are a point-in-time result; rerun before approving.
No production writes occurred. After both approved imports, assuming no concurrent
changes, expected totals are **114 teams and 104 players**.

## Player source quality and the one correction

All 84 newly imported identities were freshly retrieved from Wikidata and checked
for name, birth date, men's football classification, citizenship-country entity
type and position vocabulary. **83 passed these source checks; one needs the
reviewed correction below.** Agreement with Wikidata is not independent proof of
every claim. P27 is citizenship, not sporting nationality or a complete/current
legal-citizenship determination. Sovereign-state labels are preserved.

Joshua Kimmich (`Q13865408`) has a current erroneous P27 target `Q4261268`, whose
label is **Canda** and classification is a bryozoan genus. It is not Canada and
must not be repaired through spelling similarity. The December 5 revision history
identifies the change. The exact pre-error revision **2575999783**, retrieved and
checked for matching ID, name and birth date, contains P27 **Q183 — Germany**:

- [Exact archived Wikidata revision](https://www.wikidata.org/wiki/Special:EntityData/Q13865408.json?revision=2575999783)
- [Official Bundesliga profile](https://www.bundesliga.com/en/player/joshua-kimmich/profile)
- [Official DFB profile](https://datencenter.dfb.de/en/data-center/people/joshua-kimmich/player)

The official profiles corroborate football nationality and identity; they do not
establish every legal citizenship. The prepared correction changes **only
nationality: Canda → Germany**, based on the reviewed historical P27 claim. The
bad current claim and original server value remain in separate evidence files.
Nothing was changed on Wikidata or in Firestore.

The six older position cases (Cristiano Ronaldo, Mohamed Salah, Neymar, Vinícius
Júnior, Kevin De Bruyne and Pedri) remain untouched. Numeric `10`, `wing half` and
`centerhalf` require review; no modern role was invented. The existing iOS display
fallback remains available. No further name correction is proposed. The held
Onana candidate from the previous batch remains excluded.

The refreshed 84 players have **662 non-deprecated P54 relationship statements**:
42 have a precise end date before review; the other 620 do not establish a current
affiliation. Uncertain/year-only dates remain raw evidence, not invented days.
`affiliation_review.json` preserves those qualifiers. These are historical identity
profiles, not a current player roster. Diogo Jota's source includes a death-date
claim; retaining his identity must not imply that he is an active player.

## Team scope and current-season distinction

All **87 identities** passed source name/alias, country and men's senior
club/national classification checks: **64 clubs and 23 national teams**. The
reissued `teams_identity_prepared.json` contains the same six managed identity
fields as the original 87-row file, with no membership or qualification fields.
No valid historical identity was deleted or renamed to fit a league season.

Separate primary-publication review corroborated the 64 clubs in **2026–27**:

- [Premier League 2026/27 owners' charter](https://resources.premierleague.pulselive.com/premierleague/document/2026/08/19/d30ace20-bcd9-4868-873c-af5883831655/Premier-League-Owners-Charter-202627.pdf)
- [La Liga official clubs](https://www.laliga.com/es-GB/laliga-easports/clubes)
- [Bundesliga official table](https://www.bundesliga.com/en/bundesliga/table?view=full)
- [Serie A official 2026/27 circular](https://images.legaseriea.it/image/private/fl_attachment/prd/czailts3apyt3kuxjran.pdf)
- [LOSC official 2026/27 standings publication](https://www.losc.fr/en/node/9318?appMobile=ios)

Short publication names for Lazio, Roma and RC Deportivo were explicitly resolved
using the clubs' or league's own identity pages, rather than automatically fuzzy
matching. `team_scope_review.json` contains the per-team source keys and those
additional URLs. This is dated membership corroboration, not an automatic ongoing
season feed. The Wikidata-only audit's `currentParticipationVerified: false`
does not incorporate this separate manual primary-publication review.

The 23 national teams are **identity-only**: this audit does not establish their
qualification for either World Cup edition. Generic P118 associations, historical
participation and a national-team identity are never substituted for edition
qualification. No participation or current-roster claim enters the import batch.

## Source-code safeguards and evidence

`catalog_quality.py` now requires P27/P17 targets to have a checked country
classification; a readable label alone is insufficient. Shared and legacy player
preparation reuse the guard. The generic importer blocks the reviewed bad Canda
payload before any Firestore request. The old 84-player file remains import
history and must not be used as a correction/reimport source.

`review_catalog_imports.py` reuses existing classification, date, relationship and
schema validators. Its default uses local cached sources and cannot make hidden
network requests. An explicit bounded refresh completed with **39 Wikidata
requests**, refreshing 171 identities and their country/position target entities.
The manifest distinguishes that refresh from subsequent offline rechecks (zero
requests). Batch lookups did not request revision metadata; null source revisions
mean unavailable, not a verified revision. Kimmich's exact revisions are separately
preserved. The local CC0 cache stays ignored under `.build/`.

All new reports and approval files are in
`Backend/output/catalog_final_review/`. They contain selected public CC0 identity
facts and audit metadata, no API-Football response dumps or credentials.

## Commands from the repository root

Use the existing secure `GOOGLE_APPLICATION_CREDENTIALS` terminal configuration.
The Admin key remains ignored and untracked; the iOS plist is not an Admin key.

Fresh read-only previews:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/catalog_final_review/teams_identity_prepared.json
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/catalog_final_review/players_corrections_prepared.json
```

For **your manual approval only**, after checking those exact expected changes:

```powershell
python -B Backend/sync_wikidata_identities.py --kind teams --input Backend/output/catalog_final_review/teams_identity_prepared.json --apply
python -B Backend/sync_wikidata_identities.py --kind players --input Backend/output/catalog_final_review/players_corrections_prepared.json --apply
```

Each command requires exactly **YES**. Any other input cancels. Cancel if the
team preview contains an UPDATE or the player preview changes anything other than
Kimmich's nationality. The importer validates input hashes, verifies full document
versions inside a transaction, preserves unrelated fields and verifies read-back.
Each collection is a separate atomic transaction. Neither apply command was run.

## Executed tests and limits

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
```

**505 backend tests passed, final result OK.** New offline tests cover non-country
targets, deprecated/missing classifications, stale unsafe input, identity-bound
corrections, unnecessary occupation lookups and historical affiliation handling.
The existing Swift model contract executable decoded **114 team rows and 105
player rows** across the server snapshot and proposed files; these include
overlapping records and are not collection totals. Raw values and position
fallback checks passed. No Firebase calls were made by the Swift test.

Python 3.10 emits Google SDK support warnings. Native Xcode compilation and iPhone
interaction were not performed on Windows. No SwiftUI source, security rules,
billing, deployment or scheduler settings were changed. No paid API was called.
No commit or push was performed in this review.

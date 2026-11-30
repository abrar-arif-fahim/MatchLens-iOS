# MatchLens repository audit — 22 November 2026

The repository review started at commit `336efaf` on `main`, with a clean working
tree and 298 passing backend tests. This report covers the current source, not a
demonstrated native app build or a penetration test against deployed Firebase.
The older `CODE_AUDIT.md` describes an earlier project state.

## Scope and architecture

Reviewed `Markdown.md`, all 35 production Python modules, the 19 app Swift files,
the shared Xcode project/scheme, local JSON contracts, draft rules/indexes,
emulator tests, installed dependency metadata and existing test coverage. Ran
the backend suite and standalone Swift checks. Private `.env` and service-account
files were not opened. Official dependency/Firebase documentation was consulted;
no football-provider endpoint or live Firebase project was contacted.

The architecture is appropriate for a two-developer project:

- SwiftUI views use the main-actor `AppStore` for session and shared state.
- `FirebaseRepository` uses the native Firebase Auth/Firestore SDKs. Firebase
  Security Rules, not a supplied UID or client validation, enforce authorization.
- Python supplies data preparation, controlled Admin imports and executable
  offline reference contracts. It is not a deployed server or token verifier.
- Players/teams use Wikidata identities. Matches, competitions, events and
  highlights use separate internal identifiers; provider IDs remain separate.
- Private profiles/settings/saved references live under `users/{auth.uid}`.
- Real feeds exclude demo records. Highlight screens expose metadata only.

A new REST API, framework or database redesign is unnecessary for this scope.

## Confirmed issues corrected

| Priority | Issue | Correction and evidence |
| --- | --- | --- |
| High | An open profile/settings form could adopt a newer in-memory snapshot at save time. Its stale draft could then overwrite values fetched while the form was open. | Preserve the original profile snapshot and settings revision. `ClientEditGuard` rejects stale drafts before the repository's transaction recheck. Serialize private reloads against profile/settings saves; update forms only after a successful reload. Foundation regressions cover changed/deleted/newly created revisions. |
| Medium | An Auth change suppressed during profile recovery could leave the old recovery screen after a failed save. | Reconcile recovery failures with the actual current SDK session. This branch is source-reviewed/syntax-checked; native Auth timing still needs a Mac test. |
| Medium | Loading another event/highlight page could merge old children into a changed parent match. | `MatchDetail.appending` requires the same validated match state before merging. A conflict offers the existing refresh/retry path. Tests cover the conflict and independent pagination cursors. |
| Medium | Several Python loaders accepted padded names/abbreviations or placeholder team values that the Swift client rejected. | Reject padded/placeholder values before Firestore initialization. Retain existing values rather than silently correcting them. Regression tests cover single/batch imports and preparation references. |
| Medium | Python accepted arbitrarily large score/event integers, while Firestore has signed 64-bit integer storage. Swift converted the upper boundary through a rounded Double. | Bound Python integer fields and parse Swift NSNumber integers exactly. Tests include the largest storage integer, oversized integers, floats and booleans. This technical bound is not verification of a believable football result. |
| Medium | Direct player-output writes could truncate a previous result on disk failure. | Both player preparation paths reuse `save_json_atomic`, following the existing team-output approach. Temporary files are replaced only after successful serialization/close; cleanup runs on failure. Tests cover interruption, replacement failure, non-JSON numbers and Unicode. |
| Medium | The Firestore smoke test printed arbitrary stored values in six selected fields. | Request only those fields and reuse the existing safe, escaped display helper. Synthetic private-key-like/nested values are hidden in a regression test. |
| Medium | Native competition bindings accepted a `verified` flag without validating its review evidence/timestamp. | Require the mapping fields, nonempty evidence and a valid UTC review timestamp. Missing/invalid evidence is rejected. This validates supplied review metadata; it does not independently prove identity or reuse permission. |
| Low | “Recent” was equivalent to “All” in the match library. | Filter finished matches from the past 30 days, excluding future kickoffs. The UI explains the window; five boundary tests pass. |
| Low | Native search kept repeated whitespace; Python normalized it. Team-match pages hid counts of rejected records. | Normalize search whitespace consistently and display team-page review counts. Search regression added; native UI presentation remains untested. |
| Medium | No Python dependency manifest existed. | Added `Backend/requirements.txt` with the four direct SDK dependencies pinned to the installed tested versions, and ignored local virtual environments. No packages were installed or upgraded. |

Firestore's [documented integer type](https://firebase.google.com/docs/firestore/manage-data/data-types)
is signed 64-bit. Its [transaction guidance](https://firebase.google.com/docs/firestore/manage-data/transactions)
also requires all reads before writes and warns that callbacks can rerun. The
existing importers retain explicit confirmation and version checks; client
transaction callbacks do not update UI state or send notifications.

## Remaining issues requiring attention

| Priority | Finding | Required next action |
| --- | --- | --- |
| High | Xcode, Apple SDKs and the iOS Firebase client plist are unavailable here. SwiftUI/Firebase type-checking and linking have not run. | Follow `NATIVE_FIREBASE_SETUP.md`; resolve the pinned package and build/run on an iPhone simulator. Test sign-in, registration, restoration, sign-out, account switching and stale edits. A syntax pass is not a native build. |
| High | Draft Firestore rules have not been emulator-verified or deployed by these batches. Admin SDK tests bypass rules. | Run the loopback rule tests with supported Firebase/JDK tooling, inspect the policy and deploy manually only after review. Demonstrate two-user isolation using the client SDK. No deployed-policy conclusion is possible from this audit. |
| High | This terminal runs Python 3.10.11. Python 3.10 reached end of life on 1 October 2026. | Move the project to a supported interpreter/virtual environment and rerun the suite before live Admin work. No interpreter or global environment was modified. |
| Medium | Catalog rules return entire public documents. Native DTO allowlists cannot redact provider/private fields already stored in Firestore. | Audit the live catalog separately before exposure. The repository scan found no matching secrets, but it did not inspect cloud documents. |
| Medium | Dependency reproducibility/security verification is incomplete. | Direct Python versions are now pinned; transitive versions are not fully locked. `pip check` passed in the existing environment, but no fresh install or CVE-database scan ran. Resolve Firebase SPM on the Mac and retain its reviewed `Package.resolved`; pin emulator dev tools after testing them. |
| Medium | There is no XCTest/UI test target or CI workflow. Foundation executables cannot exercise SDK callbacks or SwiftUI lifecycle behavior. | Add native integration/UI tests on a Mac and run backend, rules and native checks on pull requests. Do not treat this audit's source fixes as live integration evidence. |
| Low | Native match pages perform repeated team/competition joins for each card. | Add a request-scoped reference cache when data volume warrants it. Keep it bounded, session-safe and in memory. No persistent cache or larger repository rewrite was added. |
| Low | Pure Python contracts import some validators from older CLI importer/preview modules, coupling offline services to Admin SDK imports. | Gradually extract shared validators if these modules are substantially extended. Avoid a broad refactor while the current interfaces and tests work. |
| Product blocker | Approved competition/match/event publication and authorized video playback remain unverified/incomplete. | Review provider permissions and actual media rights separately. Metadata-only highlights do not meet the project's final working multimedia requirement. |

[Python's version status](https://devguide.python.org/versions/) confirms the
runtime end-of-life date. [Firebase Admin Python release notes](https://firebase.google.com/support/release-notes/admin/python)
list 7.8.0 as newer than the installed 7.7.0 and recommend Python 3.11+. Updating
the environment and SDK should be a tested maintenance change, not an untested
global package upgrade during this audit. Firebase Apple SDK 13.2.0 remains the
project's exact pin; see the [official release notes](https://firebase.google.com/support/release-notes/ios).

## Executed verification

- Baseline: 298 backend tests, `OK`.
- Final: **311 backend tests, `OK`**, including 13 new offline regression tests.
- The three offline application/pipeline/analysis CLI previews succeeded,
  including fictional CREATE/UPDATE/NO CHANGE simulations.
- All **51 Python files** parsed, including tests.
- All **19 app Swift files** passed syntax parsing with the Windows Swift compiler.
- Client model checks: **105 assertions passed** (79 before this audit).
- Xcode property-list/source/package wiring: **56 assertions passed**.
- Existing form validation: **23 cases passed**; timeline arithmetic: **23 assertions passed**.
- All **14 tracked JSON files** passed UTF-8, duplicate-key and finite-JSON checks.
- Shared Xcode scheme/workspace XML parsed successfully.
- Emulator-test JavaScript passed `node --check`; rule assertions were **not run**.
- `python -B -m pip check`: **No broken requirements found**.
- Tracked-file secret/artifact pattern checks passed; private files were excluded.
- `git diff --check` passed.

Not executed: Xcode builds, simulator/device runs, package resolution, a clean
dependency installation, a vulnerability-database scan, Firebase emulator
assertions, live authentication, Firestore reads/writes or football API requests.
Pattern scans and unit tests cannot establish that every possible bug or security
vulnerability is absent.

From the repository root in PowerShell:

```powershell
python -B -m unittest discover -s Backend -p "test_*.py" -q
python -B -m pip check
```

For a manually created supported environment (requires a local Python 3.13 install
and downloads dependencies; these commands were **not executed**):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r Backend\requirements.txt
.\.venv\Scripts\python.exe -B -m unittest discover -s Backend -p "test_*.py" -q
```

Standalone Swift model checks, using the existing ignored `.build` folder:

```powershell
New-Item -ItemType Directory -Force .build/swift-validation | Out-Null
swiftc -parse-as-library MatchLensApp/Data/ClientModels.swift Tests/ClientModelTests.swift -o .build/swift-validation/client-model-tests.exe
if ($LASTEXITCODE -ne 0) { throw "Swift compilation failed" }
& .build/swift-validation/client-model-tests.exe
```

## Changed files

- Backend: `firebase_test.py`, `import_multiple_players.py`, `import_team.py`,
  `match_event_service.py`, `prepare_multiple_players.py`, `prepare_multiple_teams.py`,
  `prepare_player_data.py`, `preview_multiple_teams.py`, `validate_match_schema.py`.
- Native: `Data/ClientModels.swift`, `State/AppStore.swift`,
  `Views/Catalog/CatalogViews.swift`, `Views/Matches/MatchDetailView.swift`,
  `Views/Matches/MatchLibraryView.swift`, `Views/Profile/ProfileView.swift`.
- Tests: added `Backend/test_current_audit.py`; extended `Tests/ClientModelTests.swift`.
- Dependencies/hygiene: added `Backend/requirements.txt`; updated `.gitignore`.
- Documentation: this report and the README audit link.

No existing input/output datasets, Firebase rules/indexes, Xcode settings or
credentials were changed. No commit, push, merge or deployment was performed.

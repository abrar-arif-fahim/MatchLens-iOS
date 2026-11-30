# Native Firebase integration: source ready for Mac validation

The existing eight SwiftUI screens now use a shared AppStore and native Firebase
services. Login/Registration keep their existing forms and designs. Home, Library,
Saved and Profile share one tab bar rather than opening duplicate tab screens in
sheets. The new catalog, player/team profiles and match-detail route fill missing
destinations. Dark navy cards, blue buttons, lime accents and ML branding remain.
Appearance preferences now also support light/system colors.

**This is source integration, not a demonstrated working iOS build.** Xcode and
the iOS SDK are unavailable on this Windows machine. Swift syntax parsing and
Foundation-only tests passed; Firebase SDK type-checking, linking, simulator/device
behavior and all live Firebase operations remain pending. No app was launched,
Auth account created, database written or rules/indexes deployed by this batch.

## What is implemented

- Actual Firebase Auth createUser/signIn/signOut calls, an Auth state listener,
  restoration loading, safe errors, and authenticated/signed-out navigation.
  Demo success alerts and artificial registration delays are removed.
- Missing Firebase client configuration produces a setup screen, not a fake login.
- Auth success and profile provisioning are separate: failed profile saves retain
  the authenticated account and offer profile recovery. Registration is never
  repeated automatically. Restoration only reads; it never creates profiles or
  default settings.
- Firestore server reads for paged players, teams, matches, details, events,
  metadata-only highlights and the current user's data. Pages have 20 results plus
  one lookahead document; source queries conform to the draft rule limits.
- Accent-insensitive search over loaded pages, with explicit load-more controls.
  No global substring search or verified roster/statistics data is invented.
- Existing competition_mappings.json is bundled directly and reused. Match joins
  validate team IDs and reviewed provider/internal competition identities.
- Private profile/settings/favorite/watchlist changes use owned-document
  transactions, explicit user actions, server timestamps, conflict checks and
  read-back. Desired saved state is idempotent; stale targets can be removed.
- UID/session generation checks reject stale async responses. Sign-out clears
  private state; transaction callbacks recheck the current Auth UID. Firestore uses
  memory-only caching and server reads, avoiding persistent provider/private data.
- No video URLs, downloads or playback. The replay layout shows metadata markers
  and a video-unavailable state. Unknown durations/scores remain unavailable.

The media/provenance restrictions remain in force. Real feeds query isDemo=false.
If an explicitly saved demo record is opened, details/analysis/timeline display a
fictional-data banner. No fallback sample matches are inserted into real feeds.

## Exact Mac setup

1. Retrieve the configuration commit in the Mac checkout using `git fetch origin`,
   `git switch main`, then `git pull --ff-only origin main`. Preserve any local Mac
   changes before switching or pulling; do not reset or discard teammate work.
2. Install **Xcode 26.2 or later** and an iOS Simulator runtime. The project pins
   Firebase Apple SDK **13.2.0**, which requires the modern Xcode toolchain. The app
   deployment target remains iOS 17. See the official
   [Firebase setup](https://firebase.google.com/docs/ios/setup) and
   [SDK release notes](https://firebase.google.com/support/release-notes/ios).
3. Open the existing project from the repository root:

~~~sh
open MatchLens.xcodeproj
~~~

4. Let Xcode resolve the existing Firebase package reference. It already links
   FirebaseCore, FirebaseAuth and FirebaseFirestore; do not add a duplicate package.
   Package resolution was not performed on Windows.
5. In Firebase Console, use the existing MatchLens project. Confirm/register its
   **Apple iOS app** with the exact bundle identifier used by the target. The current
   placeholder is com.example.MatchLens. If the Firebase app uses another identifier,
   change the target's identifier to that registered value; do not guess.
6. Keep that iOS app's existing **GoogleService-Info.plist** at the repository root,
   beside MatchLens.xcodeproj. The project now references this exact root file in
   **MatchLens > Build Phases > Copy Bundle Resources** once; do not add another
   copy. The existing root client plist is intentionally tracked at the owner's
   request, so cloning/pulling this branch supplies it without another download.
   Keep its filename and contents unchanged.
   This is an iOS client configuration, never the Admin service-account JSON.
   Only standard iOS client configuration is included; Admin credentials, private
   keys and .env files remain excluded. Client configuration does not grant access
   to private data; Firebase Auth and deployed security rules enforce that access.
7. Confirm **Authentication > Sign-in method > Email/Password** is enabled.
   Bootstrap checks that the plist bundle ID matches the running app.
8. Review/audit the Firestore access policy below **before testing any write**.
   Use the emulator security tests before manually deploying any reviewed rules.
9. Select the **MatchLens** scheme and an installed **iPhone simulator**, then
   press Command-R. For a physical device, select the appropriate development
   team under Signing & Capabilities. Do not use My Mac.

The app delegate configures Firebase once. The target disables delegate swizzling
for this SwiftUI Email/Password flow. No Analytics, Messaging, Storage, Admin SDK
or football-provider key is added to the iOS target.

## Rules for inspection: no deployment performed

Firebase/firestore.rules already describes the schema used by the native client;
no new permission expansion is necessary:

- Signed-in users may read curated catalog collections using bounded queries.
  Client writes to players/teams/competitions/matches/events/highlights are denied.
- Only request.auth.uid may access users/{uid} and its settings/favorites/watchlist.
- Exact private fields and schemaVersion=1 are required. Profiles use uid,
  displayName, createdAt and updatedAt; email/password remain Firebase Auth data.
- Server timestamps are required for create/update. createdAt/UID cannot be
  overwritten by profile edits. Favorite/watchlist records are immutable except
  for owner removal, with canonical IDs and existing public targets.
- Highlight reads require unconfirmed rights and null media references. The client
  requests those same filters and never enables actual media playback.

**Local rules verification, 30 November 2026:** all **24 emulator tests passed**
against the loopback-only `demo-matchlens` project. This supersedes the earlier
unverified-rule status below. The rules are still a prototype for review and have
not been deployed. Review the index file too; the emulator does not establish
that production composite indexes exist.

The reported published `allow read, write: if false` policy blocks the initial
`users/{Firebase Auth UID}` read and the subsequent
`users/{uid}/settings/preferences` read. Authentication succeeding does not create
a Firestore profile or bypass rules. The local rules already contained owner
access; the published policy must be replaced manually with the complete reviewed
`Firebase/firestore.rules` file. Keep its final deny-all fallback: specific allowed
paths still work, while unrecognized paths stay closed.

Missing own-profile and own-settings reads must be permitted. The native client
uses a missing profile to offer explicit profile recovery, and missing preferences
to show defaults. Profile creation is an explicit transaction using `uid`,
`displayName`, `schemaVersion=1` and server `createdAt`/`updatedAt` timestamps.
Only `displayName` and server `updatedAt` can subsequently change. Do not add email,
password or roles to these documents, and do not repeat Firebase registration to
recover a missing profile.

### Repeating the local security tests

Node and a JDK 21+ must be available; select the JDK with JAVA_HOME/PATH if the
default `java` is older. The tested developer-tool versions were Firebase JS
13.4.0, rules-unit-testing 6.0.0 and Firebase CLI 15.37.0, with emulator 1.22.0.
These tools are used only for tests and are not iOS dependencies.

~~~powershell
Set-Location Firebase
npm.cmd install --no-save --package-lock=false --ignore-scripts --no-audit --no-fund firebase@13.4.0 @firebase/rules-unit-testing@6.0.0 firebase-tools@15.37.0
npx.cmd --no-install firebase emulators:exec --config firebase.emulator.json --only firestore --project demo-matchlens "node --test tests/firestore.rules.test.mjs"
Set-Location ..
~~~

No Firebase login, production project, private credentials or deployment is needed.
Tests reject non-loopback endpoints and seed only fictional emulator documents.
Avoid verbose/debug logging and never share raw CLI logs: the CLI can include
environment details. Generated tools/logs are ignored by Git. The verification
run removed credential environment variables from its child process, and its
local diagnostic logs were removed afterward.

### Access paths and audit outcomes

| Exact path | Permitted client access |
| --- | --- |
| `users/{uid}` | Owner get/create; validated display-name update; no list/delete |
| `users/{uid}/settings/preferences` | Owner get/create/update with exact fields; no list/delete |
| `users/{uid}/favorites/{targetType}_{targetId}` | Owner get/bounded list/create/delete; no update |
| `users/{uid}/watchlist/{matchId}` | Owner get/bounded list/create/delete; no update |
| `players/{id}`, `teams/{id}`, `competitions/{id}`, `matches/{id}`, `matchEvents/{id}` | Authenticated get/bounded list; no client writes |
| `highlights/{id}` | Authenticated metadata-only get/bounded list with matching rights/media filters; no client writes |
| All other paths and descendants | Denied |

Audit outcomes: unauthenticated queries and cross-user reads/writes were denied;
UID spoofing, role/extra-field injection, immutable timestamp edits, invalid types,
oversized names and missing required fields were denied on create/update. Saved
entries require canonical IDs and existing targets; they cannot be edited or used
to write catalog data. Stale targets can still be removed by their owner. Bounded
queries match the native 20+1 pagination, feeds, event and highlight queries.
Profile/settings transactions and missing-document recovery passed.

Private subcollections deliberately do not require an existing parent profile:
they remain scoped to the authenticated path UID during profile recovery. There
are no client counters, privileged roles or catalog state transitions to mutate.
Schema version is restricted to integer 1. Unknown paths and collection-group
enumeration are denied. String fields are bounded directly, by a fixed enum, or
by equality with the trusted Auth UID. No authorization bypass was found in the
tested local rule scope. Catalog contents and production deployment remain outside
this assessment; full documents must be audited separately as explained below.

Scoped rule assessment (not a production security guarantee):

~~~json
{"score":5,"summary":"Owner isolation and schema/query checks passed locally; production data and deployed behavior remain unverified.","findings":[]}
~~~

Executed alongside the rules tests: **311 backend tests OK**, all **19 app Swift
files parsed**, and Foundation executables passed **105 client-model assertions,
63 project assertions, 23 authentication cases and 23 replay assertions**. No
native Xcode build was possible on Windows. No rules/indexes were deployed and no
production records or Swift files were changed. After manually publishing, use
the existing profile retry/recovery action; verify real-device behavior separately.

Rules do not redact fields: audit existing public documents for private/provider
extras before exposing them to a client. The app constructs only the allowed DTOs,
but the SDK still receives full documents. Admin ingestion/reuse permissions must
be reviewed independently. The initial confirmed cloud dataset contains five
players and five teams; real competition/match availability was not inspected.
Empty feeds and permission errors are shown honestly.

## Manual functional test checklist

Do these checks after reviewing/deploying the appropriate rules yourself:

1. A missing root plist can fail Xcode's resource-copy build step. If configuration
   is absent or mismatched in a built app, bootstrap shows its setup message.
2. Invalid forms and incorrect password: clear errors; no navigation to Home.
3. Registration: a real Auth user plus owned profile are created only after the
   Create Account action. Never use this as a read-only test. If profile writing
   fails, retry profile recovery; do not create the same account again.
4. Sign-in, app relaunch/session restoration, sign-out, and account switching.
   Check that no previous user's profile/settings/saved items appear.
5. Player/team search, pagination, detail fields and source attribution; failed
   network/rule reads must not become fake empty successes.
6. Published match details: UTC kickoff, nullable scores and separate regulation/
   extra-time/shootout values. No invented statistics or player club membership.
7. Save/remove a player, team, match, metadata highlight and match watchlist entry.
   Confirm read-back, no duplicates and successful removal of a stale target.
8. Change display name/settings. Use a second device/client to change settings
   between read/save: stale edits must conflict rather than overwrite.
9. Use a second Auth user to verify private data access is denied. Python/Admin
   reads cannot demonstrate client security because Admin bypasses these rules.
10. Highlight markers remain metadata-only; there must be no video download/playback.
    Verify VoiceOver, keyboard, landscape, small iPhones and light/dark appearance.

Push notification delivery, account deletion, verified lineups/statistics, licensed
media and expanded approved data are outside this batch.

## Executed checks and pending native build

- Full Python suite: **298 tests, OK**.
- All **19 app Swift files**: syntax parsing passed. This does not type-check
  SwiftUI or Firebase against an Apple SDK.
- Client model executable: **79 assertions passed**, using local schema fixtures.
- Project structure executable: **56 assertions passed**, including property-list
  parsing, source/resource membership, one app entry and SDK product wiring.
- Existing authentication validation: **23 cases passed**.
- Existing replay arithmetic: **23 assertions passed**.
- Xcode build, simulator/device tests, package resolution and live Firebase
  Auth/Firestore/rule tests: **NOT EXECUTED**.

On the Mac:

~~~sh
xcodebuild -list -project MatchLens.xcodeproj
xcodebuild -resolvePackageDependencies -project MatchLens.xcodeproj -scheme MatchLens
xcodebuild -showdestinations -project MatchLens.xcodeproj -scheme MatchLens
xcodebuild -project MatchLens.xcodeproj -scheme MatchLens -configuration Debug \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath .build/xcode \
  CODE_SIGNING_ALLOWED=NO build
~~~

The last command compiles without launching. Run manually with Command-R on a
specific simulator to test the configured app. If it fails, treat the source
integration as pending and fix the reported native errors before calling it complete.

After a successful simulator build, verify the actual packaged file without
printing its contents:

~~~sh
test -f .build/xcode/Build/Products/Debug-iphonesimulator/MatchLens.app/GoogleService-Info.plist \
  && echo "Firebase client plist is present in the built app"
~~~

## Firebase project packaging update — 30 November 2026

The existing root plist was linked once with a Windows-compatible Xcode project
object parser, after the bundled Swift project tool failed on Windows dependency
symlinks. The parser needed a local tokenizer compatibility adjustment for inline
OpenStep arrays; no raw project-text edits were used. Tool downloads/builds stay
under ignored .build/. Debug/Release now include $(inherited) and -ObjC linker
flags. The exact Firebase 13.2.0 pin, com.example.MatchLens identifier and existing
single guarded configuration site are preserved. No configuration values were
printed, and the supplied plist contents were unchanged.

The root plist was already tracked before this update. It was initially ignored
and staged for removal, then the owner explicitly requested tracking it for Mac
transfer. That deletion has been reversed and the root-specific ignore rule
removed. The same client plist is retained unchanged. It was checked for standard
iOS client fields and absence of Admin/service-account/private-key content without
printing configuration values. Earlier Git history is unchanged.

This Windows session has no xcodebuild/xcrun, Apple SDKs or simulator. App package
resolution, native compilation, built-app resource verification and iPhone signing
remain Mac steps. The project uses automatic signing but no development team is
selected. In Xcode > Settings > Apple Accounts, add your account; then choose your
team under MatchLens > Signing & Capabilities. Keep com.example.MatchLens unchanged.
If Apple reports that this identifier is unavailable to your team, review that
error before changing it. Select your paired iPhone, enable Developer Mode and
accept the device's Trust prompt as required. No device readiness is claimed here.

Executed for this packaging update: 311 backend tests OK; 63 project-structure
assertions; 105 model assertions; 23 form-validation cases; 23 timeline assertions.
All 19 app Swift files passed syntax parsing. A saved-project semantic comparison
confirmed that existing objects were preserved, with only the resource reference
and target linker flags added. No native build or built-app resource check ran.

Foundation-only checks from the repository root:

~~~sh
swiftc -parse-as-library MatchLensApp/Data/ClientModels.swift Tests/ClientModelTests.swift \
  -o /tmp/matchlens-client-tests && /tmp/matchlens-client-tests
swiftc -parse-as-library Tests/ProjectStructureTests.swift \
  -o /tmp/matchlens-project-tests && /tmp/matchlens-project-tests
python -B -m unittest discover -s Backend -p "test_*.py" -q
~~~

No generated executables, SDK checkouts, private credentials or provider response
datasets are part of the commit. Existing Python 3.10 Google-library support
warnings remain an environment issue; the backend suite still passes.

import Foundation

// Foundation-only tests against the existing local schemas; never imports Firebase.
@main
struct ClientModelTests {
    static var checks = 0
    static func expect(_ value: @autoclosure () throws -> Bool, _ label: String) rethrows {
        let result = try value()
        precondition(result, label); checks += 1
    }
    static func rejects(_ label: String, _ operation: () throws -> Void) {
        var rejected = false
        do { try operation() } catch { rejected = true }
        expect(rejected, label)
    }
    static func json(_ path: String) throws -> [String: Any] {
        let data = try Data(contentsOf: URL(fileURLWithPath: path))
        guard let result = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw ClientError.invalidData("local test input")
        }
        return result
    }
    static func main() throws {
        let matchRows = try json("Backend/input/match_schema_test_cases.json")["matches"] as! [[String: Any]]
        for row in matchRows {
            let record = try MatchRecord(id: row["matchId"] as! String, data: row)
            expect(record.isDemo, "Fictional schema cases retain their provenance")
            expect(record.sourceMatchId == nil, "Demo IDs are not provider fixture IDs")
        }
        let players = try json("Backend/output/players_prepared.json")["players"] as! [[String: Any]]
        for row in players {
            let record = try PlayerRecord(id: row["documentId"] as! String, data: row)
            expect(record.id == "wikidata_" + record.wikidataId, "Player identity format")
        }
        let teams = try json("Backend/output/teams_prepared.json")["teams"] as! [[String: Any]]
        for row in teams {
            let record = try TeamRecord(id: row["teamId"] as! String, data: row)
            expect(!record.name.isEmpty, "Team labels are present")
        }
        let rawCatalog = try json("Backend/input/competition_mappings.json")
        let catalog = try CompetitionBindings(data: rawCatalog)
        expect(catalog.providerIDs.count == 4, "Reuse all four reviewed provider mappings")
        expect(catalog.providerIDs["140"] == "competition_la_liga", "Separate provider/internal competition IDs")
        for changes: [String: Any] in [
            ["verificationEvidence": NSNull()], ["verificationEvidence": "unknown"],
            ["verifiedAt": NSNull()], ["verifiedAt": "2030-02-30T00:00:00Z"],
            ["verifiedAt": "2030-01-01T00:00:00+00:00"],
        ] {
            var invalidCatalog = rawCatalog
            var rows = invalidCatalog["providerMappings"] as! [[String: Any]]
            rows[0].merge(changes) { _, new in new }; invalidCatalog["providerMappings"] = rows
            rejects("Verified mappings require review evidence and a valid UTC timestamp") {
                _ = try CompetitionBindings(data: invalidCatalog)
            }
        }
        var missingCatalogField = rawCatalog; missingCatalogField.removeValue(forKey: "seasons")
        rejects("Catalog structure is required even when no seasons are mapped") { _ = try CompetitionBindings(data: missingCatalogField) }
        var duplicate = rawCatalog
        var mappings = duplicate["providerMappings"] as! [[String: Any]]
        mappings.append(mappings[0]); duplicate["providerMappings"] = mappings
        rejects("Duplicate provider mappings fail") { _ = try CompetitionBindings(data: duplicate) }
        mappings = rawCatalog["providerMappings"] as! [[String: Any]]
        mappings.append(["provider": "API-Football", "providerCompetitionId": "900001", "status": "pending",
                         "competitionId": NSNull(), "verificationEvidence": NSNull(), "verifiedAt": NSNull()])
        var pending = rawCatalog; pending["providerMappings"] = mappings
        let withPending = try CompetitionBindings(data: pending)
        expect(withPending.providerIDs["900001"] == nil, "Pending mappings are not guessed")

        let prototype = matchRows[0], id = prototype["matchId"] as! String
        try expect(try DocumentFields(data: ["score": Int64.max]).integer("score") == Int.max, "Exact signed 64-bit integer boundary")
        rejects("Unsigned integers beyond the Firestore range fail") {
            _ = try DocumentFields(data: ["score": UInt64.max]).integer("score")
        }
        let invalid: [[String: Any]] = [
            ["homeTeamId": prototype["awayTeamId"]!], ["homeScore": true], ["homeScore": 1.5],
            ["awayScore": NSNull()], ["status": "AET"], ["status": "scheduled"], ["isDemo": 1],
            ["source": "API-Football"], ["kickoffUtc": "2030-02-30T00:00:00Z"],
            ["kickoffUtc": "2030-01-01T18:00:00+00:00"], ["kickoffUtc": NSNull()],
            ["kickoffUtc": StoreStamp(seconds: 1_893_520_800, nanoseconds: 1)],
            ["finishType": NSNull()], ["extraTimeHomeScore": 0, "extraTimeAwayScore": 0],
            ["matchId": "match_wrong_namespace"],
        ]
        for changes in invalid {
            var row = prototype; row.merge(changes) { _, new in new }
            rejects("Invalid score/status/identity/UTC fields fail") { _ = try MatchRecord(id: id, data: row) }
        }
        var missing = prototype; missing.removeValue(forKey: "homeScore")
        rejects("Missing score is distinct from explicit null") { _ = try MatchRecord(id: id, data: missing) }
        // Optional sync metadata never falls back to kickoff or a client fetch.
        let freshnessNow = try DocumentFields.date("2026-12-05T12:00:00Z", format: "yyyy-MM-dd'T'HH:mm:ss'Z'")
        let unknownFreshness = ClientFreshness(value: nil)
        expect(unknownFreshness.state(now: freshnessNow) == .unavailable, "Missing last sync remains unknown")
        expect(ClientFreshness(value: NSNull()).state(now: freshnessNow) == .unavailable, "Explicit null last sync remains unknown")
        let recentFreshness = ClientFreshness(value: "2026-12-05T11:40:00Z")
        expect(recentFreshness.state(now: freshnessNow) == .fresh, "Recent successful sync is recognized")
        expect(recentFreshness.state(now: freshnessNow.addingTimeInterval(11 * 60)) == .stale, "Stored status ages into stale data without another request")
        expect(ClientFreshness(value: "2026-12-05T11:30:00Z").state(now: freshnessNow) == .fresh, "Thirty-minute threshold is explicit")
        expect(ClientFreshness(value: "2026-12-05T11:29:59Z").state(now: freshnessNow) == .stale, "Past the threshold is stale")
        expect(ClientFreshness(value: "2026-12-05T12:04:59Z").state(now: freshnessNow) == .fresh, "Small client clock skew is tolerated")
        expect(ClientFreshness(value: "2026-12-05T12:05:01Z").state(now: freshnessNow) == .unconfirmed, "Larger future timestamps are not claimed successful")
        expect(recentFreshness.state(now: freshnessNow, staleAfter: 0) == .unavailable, "Invalid freshness thresholds fail closed")
        for value: Any in ["2026-02-30T12:00:00Z", "2026-12-05T12:00:00+00:00", "2026-12-05", 1, true,
                            StoreStamp(seconds: 0, nanoseconds: -1), StoreStamp(seconds: Int64.max, nanoseconds: 0)] {
            let invalid = ClientFreshness(value: value)
            expect(invalid.invalidMetadata && invalid.state(now: freshnessNow) == .unavailable, "Invalid refresh metadata cannot imply live freshness")
        }
        let projectedSync = StoreStamp(seconds: Int64(freshnessNow.timeIntervalSince1970) - 60, nanoseconds: 123)
        expect(ClientFreshness(value: projectedSync).state(now: freshnessNow) == .fresh, "Native timestamp projection is accepted without rounding it to a kickoff")
        let originalNoSync = try MatchRecord(id: id, data: prototype)
        expect(originalNoSync.freshness.lastSyncedAt == nil, "Kickoff does not become last successful sync")
        var metadataRow = prototype; metadataRow["lastSyncedAtUtc"] = "2026-12-05T11:40:00Z"
        let demoWithMetadata = try MatchRecord(id: id, data: metadataRow)
        expect(ClientPresentation.updateTime(demoWithMetadata, now: freshnessNow).contains("Fictional"), "Demo metadata never implies a live update")
        expect(ClientPresentation.matchStatus(demoWithMetadata).hasPrefix("Fictional"), "Fictional status remains explicitly fictional")
        metadataRow["lastSyncedAtUtc"] = "invalid optional metadata"
        try expect(try MatchRecord(id: id, data: metadataRow).freshness.invalidMetadata, "Malformed optional metadata does not hide an otherwise valid match")
        var real = prototype
        real.merge(["matchId": "match_api_football_fixture_900001", "isDemo": false, "source": "API-Football",
                    "sourceMatchId": "900001", "sourceCompetitionId": "140", "competitionId": "competition_la_liga"]) { _, new in new }
        let syntheticRealContract = try MatchRecord(id: "match_api_football_fixture_900001", data: real)
        try catalog.validate(syntheticRealContract, competition: catalog.competitions["competition_la_liga"]!)
        expect(syntheticRealContract.sourceMatchId == "900001", "Synthetic real-source branch preserves provider ID")
        // These are fictional in-memory contracts, not actual football results or new mappings.
        expect(FootballCompetition.allCases.count == 6, "Active scope has exactly six competition candidates")
        expect(FootballScope.available(.laLiga, catalog: catalog), "Existing reviewed league mapping is reusable")
        expect(!FootballScope.available(.premierLeague, catalog: catalog), "Unreviewed mappings are not invented")
        expect(catalog.providerIDs["143"] != nil && catalog.providerIDs["667"] != nil && catalog.providerIDs["556"] != nil,
               "Excluded competition mappings are retained for existing saved data")
        var activeRow = real; activeRow["season"] = "2026"
        let activeMatch = try MatchRecord(id: "match_api_football_fixture_900001", data: activeRow)
        var storedLiveRow = activeRow; storedLiveRow["status"] = "live"; storedLiveRow["finishType"] = NSNull()
        let storedLive = try MatchRecord(id: activeMatch.id, data: storedLiveRow)
        expect(ClientPresentation.matchStatus(storedLive) == "Provider reported in progress", "A saved provider live status is not a real-time claim")
        expect(ClientPresentation.updateNotice(storedLive, now: freshnessNow).contains("Refresh unverified"), "Unknown live freshness is explicit")
        expect(ClientPresentation.updateTime(storedLive, now: freshnessNow).contains("unavailable"), "No fake last update is generated from kickoff")
        storedLiveRow["lastSyncedAtUtc"] = "2026-12-05T11:00:00Z"
        let staleLive = try MatchRecord(id: activeMatch.id, data: storedLiveRow)
        expect(ClientPresentation.updateNotice(staleLive, now: freshnessNow).contains("Stale data"), "Old provider live status is visibly stale")
        expect(ClientPresentation.updateTime(staleLive, now: freshnessNow).contains("11:00 UTC"), "Known synchronization is displayed in UTC")
        storedLiveRow["lastSyncedAtUtc"] = "2026-12-05T12:06:00Z"
        let futureLive = try MatchRecord(id: activeMatch.id, data: storedLiveRow)
        expect(ClientPresentation.updateTime(futureLive, now: freshnessNow) == "Update time is unconfirmed", "Future update metadata is not called successful")
        expect(ClientPresentation.updateNotice(futureLive, now: freshnessNow).contains("requires review"), "Future update metadata needs review")
        storedLiveRow["lastSyncedAtUtc"] = "2026-12-05T11:59:00Z"
        let recentLive = try MatchRecord(id: activeMatch.id, data: storedLiveRow)
        expect(ClientPresentation.updateNotice(recentLive, now: freshnessNow).contains("may be delayed"), "Recent metadata does not promise uninterrupted real-time scores")
        expect(FootballScope.includes(activeMatch, catalog: catalog), "Reviewed selected league and requested season enter the feed")
        expect(!FootballScope.includes(activeMatch, catalog: catalog, selection: .premierLeague), "Competition selector does not mix leagues")
        expect(!FootballScope.includes(activeMatch, catalog: catalog, season: "2022"), "Selected season is independent of kickoff date")
        var oldEdition = activeRow; oldEdition["season"] = "2024"
        try expect(!FootballScope.includes(MatchRecord(id: activeMatch.id, data: oldEdition), catalog: catalog), "Domestic editions outside initial 2026 scope are excluded")
        for providerID in ["143", "667", "556", "2", "32", "900001"] {
            var excluded = activeRow; excluded["sourceCompetitionId"] = providerID
            try expect(!FootballScope.includes(MatchRecord(id: activeMatch.id, data: excluded), catalog: catalog),
                       "Cups, friendlies, qualifiers and unknown provider namespaces stay out")
        }
        expect(FootballCompetition.worldCup.teamKind == "national" && FootballCompetition.laLiga.teamKind == "club",
               "National tournament and club selection remain distinct")
        var worldCatalog = rawCatalog
        var competitionRows = worldCatalog["competitions"] as! [[String: Any]]
        competitionRows.append(["competitionId": "competition_fictional_world_cup_contract", "name": "FIFA World Cup",
                                "competitionType": "internationalTournament", "country": NSNull(), "region": "World",
                                "isDemo": false, "source": "manual"])
        var worldMappings = worldCatalog["providerMappings"] as! [[String: Any]]
        worldMappings.append(["provider": "API-Football", "providerCompetitionId": "1",
                              "competitionId": "competition_fictional_world_cup_contract", "status": "verified",
                              "verificationEvidence": "Fictional local rule test only; never saved as a real mapping.",
                              "verifiedAt": "2026-01-01T00:00:00Z"])
        worldCatalog["competitions"] = competitionRows; worldCatalog["providerMappings"] = worldMappings
        let worldBindings = try CompetitionBindings(data: worldCatalog)
        var worldRow = activeRow
        worldRow["sourceCompetitionId"] = "1"; worldRow["competitionId"] = "competition_fictional_world_cup_contract"
        for season in ["2022", "2026"] {
            worldRow["season"] = season
            try expect(FootballScope.includes(MatchRecord(id: activeMatch.id, data: worldRow), catalog: worldBindings), "Selected World Cup editions are historical national-team browsing")
        }
        worldRow["season"] = "2030"
        try expect(!FootballScope.includes(MatchRecord(id: activeMatch.id, data: worldRow), catalog: worldBindings), "Unknown World Cup edition is not invented")
        worldRow["season"] = "2026"; worldRow["status"] = "live"; worldRow["finishType"] = NSNull()
        try expect(!FootballScope.includes(MatchRecord(id: activeMatch.id, data: worldRow), catalog: worldBindings), "Historical World Cup is never shown as live")
        var wrongGender = competitionRows[0]; wrongGender["name"] = "La Liga Women"
        try expect(!FootballCompetition.laLiga.accepts(CompetitionRecord(id: wrongGender["competitionId"] as! String, data: wrongGender)), "Obvious women's-competition mismatch is rejected")
        var wrongCountry = competitionRows[0]; wrongCountry["country"] = "France"
        try expect(!FootballCompetition.laLiga.accepts(CompetitionRecord(id: wrongCountry["competitionId"] as! String, data: wrongCountry)), "Scope checks country as well as provider number")
        let providerEventID = "event_api_football_fixture_900001__goal_1"
        let providerEvent: [String: Any] = ["eventId": providerEventID, "matchId": activeMatch.id,
            "teamId": activeMatch.homeTeamId, "playerId": NSNull(), "eventType": "goal", "matchMinute": 20,
            "addedTime": NSNull(), "label": "Fictional provider event", "isDemo": false, "source": "API-Football"]
        try expect(try EventRecord(id: providerEventID, data: providerEvent, parent: activeMatch).kind == "goal",
                   "In-memory provider events preserve source when parent uses the same provider")
        var manualParentRow = activeRow; manualParentRow["source"] = "manual"
        let manualParent = try MatchRecord(id: activeMatch.id, data: manualParentRow)
        rejects("Provider events require a matching provider parent") {
            _ = try EventRecord(id: providerEventID, data: providerEvent, parent: manualParent)
        }
        rejects("Do not invent a provider mapping") {
            var unknown = real; unknown["sourceCompetitionId"] = "900002"
            try catalog.validate(MatchRecord(id: "match_api_football_fixture_900001", data: unknown),
                                 competition: catalog.competitions["competition_la_liga"]!)
        }

        let demoCompetitionRow = (try json("Backend/input/competition_schema_example.json")["competitions"] as! [[String: Any]])[0]
        let demoCompetitionID = demoCompetitionRow["competitionId"] as! String
        let demoCompetition = try CompetitionRecord(id: demoCompetitionID, data: demoCompetitionRow)
        var parentRow = prototype; parentRow["competitionId"] = demoCompetitionID
        let parent = try MatchRecord(id: id, data: parentRow)
        let kickoff = parent.kickoff!
        expect(ClientPresentation.isRecent(parent, now: kickoff), "Recent includes a finished match at the boundary")
        expect(ClientPresentation.isRecent(parent, now: kickoff.addingTimeInterval(30 * 86400)), "Recent includes the last 30 days")
        expect(!ClientPresentation.isRecent(parent, now: kickoff.addingTimeInterval(30 * 86400 + 1)), "Recent excludes older fixtures")
        expect(!ClientPresentation.isRecent(parent, now: kickoff.addingTimeInterval(-1)), "A future kickoff is not recent history")
        let scheduledRow = matchRows.first { $0["status"] as? String == "scheduled" }!
        let scheduled = try MatchRecord(id: scheduledRow["matchId"] as! String, data: scheduledRow)
        expect(!ClientPresentation.isRecent(scheduled, now: scheduled.kickoff!), "An unplayed match is not a recent result")
        let card = MatchCard(match: parent, home: try TeamRecord(id: teams[0]["teamId"] as! String, data: teams[0]),
                             away: try TeamRecord(id: teams[1]["teamId"] as! String, data: teams[1]),
                             competition: demoCompetition)
        let firstDetail = MatchDetail(card: card, events: [], highlights: [], players: [:],
                                      eventsCursor: "older-events", highlightsCursor: "older-highlights")
        let nextDetail = MatchDetail(card: card, events: [], highlights: [], players: [:],
                                     eventsCursor: "next-events", highlightsCursor: "next-highlights")
        let eventPage = try firstDetail.appending(nextDetail, eventsPage: true)
        expect(eventPage.eventsCursor == "next-events" && eventPage.highlightsCursor == "older-highlights", "Independent event-page cursor")
        let highlightPage = try firstDetail.appending(nextDetail, eventsPage: false)
        expect(highlightPage.eventsCursor == "older-events" && highlightPage.highlightsCursor == "next-highlights", "Independent highlight-page cursor")
        var changedParent = parentRow; changedParent["season"] = "Changed fictional edition"
        let changedCard = MatchCard(match: try MatchRecord(id: id, data: changedParent), home: card.home, away: card.away, competition: card.competition)
        rejects("Changing a match between pages requires a refresh") {
            _ = try firstDetail.appending(MatchDetail(card: changedCard, events: [], highlights: [], players: [:],
                                                    eventsCursor: nil, highlightsCursor: nil), eventsPage: true)
        }
        var event: [String: Any] = ["eventId": "demo_event_regular_001__goal_1", "matchId": id,
            "teamId": parent.homeTeamId, "playerId": NSNull(), "eventType": "goal", "matchMinute": 45,
            "addedTime": 2, "label": "Fictional goal", "isDemo": true, "source": "demo"]
        let eventID = event["eventId"] as! String
        try expect(try EventRecord(id: eventID, data: event, parent: parent).clock == "45+2", "Added time stays separate")
        event["matchMinute"] = NSNull(); event["addedTime"] = NSNull()
        try expect(try EventRecord(id: eventID, data: event, parent: parent).clock == "Unknown minute", "Unknown clock remains unknown")
        event["addedTime"] = 1
        rejects("Added time requires a base minute") { _ = try EventRecord(id: eventID, data: event, parent: parent) }
        event["addedTime"] = NSNull(); event["isDemo"] = false
        rejects("Event provenance cannot change silently") { _ = try EventRecord(id: eventID, data: event, parent: parent) }
        expect(!ClientID.child("demo_event_other__goal_1", matchID: id, kind: "event"), "Reject cross-match child ID")
        var highlight: [String: Any] = ["highlightId": "demo_highlight_regular_001__clip_1", "matchId": id,
            "title": "Fictional virtual timeline", "mediaType": NSNull(), "mediaReference": NSNull(),
            "durationSeconds": 120, "rightsStatus": "unconfirmed", "rightsEvidence": NSNull(),
            "markers": [["eventId": eventID, "videoSeconds": 30.5]], "isDemo": true, "source": "demo"]
        let highlightID = highlight["highlightId"] as! String
        try expect(try HighlightRecord(id: highlightID, data: highlight, parent: parent).markers[0].seconds == 30.5, "Fractional clip timestamps")
        for changes: [String: Any] in [
            ["rightsStatus": "authorized"], ["mediaReference": "fictional_nonexistent.mp4"],
            ["durationSeconds": NSNull()], ["durationSeconds": true],
            ["markers": [["eventId": eventID, "videoSeconds": -1]]],
            ["markers": [["eventId": eventID, "videoSeconds": 121]]],
            ["markers": [["eventId": eventID, "videoSeconds": true]]],
            ["markers": [["eventId": eventID, "videoSeconds": Double.infinity]]],
            ["markers": [["eventId": eventID, "videoSeconds": 1], ["eventId": eventID, "videoSeconds": 2]]],
        ] {
            var data = highlight; data.merge(changes) { _, new in new }
            rejects("Media and marker restrictions") { _ = try HighlightRecord(id: highlightID, data: data, parent: parent) }
        }
        highlight["durationSeconds"] = NSNull(); highlight["markers"] = [[String: Any]]()
        try expect(try HighlightRecord(id: highlightID, data: highlight, parent: parent).duration == nil, "No invented video duration")

        let stamp = StoreStamp(seconds: 1_893_456_000, nanoseconds: 123456789)
        let next = StoreStamp(seconds: stamp.seconds, nanoseconds: 123456790)
        expect(stamp < next && stamp != next, "Preserve exact revision nanoseconds")
        let profile: [String: Any] = ["uid": "test-alice", "displayName": "Fictional fan", "schemaVersion": 1,
                                     "createdAt": stamp, "updatedAt": next]
        try expect(try UserProfile(uid: "test-alice", data: profile).updatedAt == next, "Profile timestamps remain exact")
        let originalProfile = try UserProfile(uid: "test-alice", data: profile)
        try ClientEditGuard.profile(expected: originalProfile, current: originalProfile)
        expect(true, "An unchanged profile snapshot may be edited")
        var newerProfile = profile; newerProfile["displayName"] = "Newer fictional name"
        rejects("A stale profile form cannot adopt a newer in-memory version") {
            try ClientEditGuard.profile(expected: originalProfile, current: UserProfile(uid: "test-alice", data: newerProfile))
        }
        rejects("An editing form cannot create a missing profile") { try ClientEditGuard.profile(expected: nil, current: nil) }
        rejects("Cross-user profile rejected") { _ = try UserProfile(uid: "test-bob", data: profile) }
        var secretField = profile; secretField["password"] = "fictional-invalid-field"
        rejects("No credential fields in profile") { _ = try UserProfile(uid: "test-alice", data: secretField) }
        let preferences: [String: Any] = ["favoriteTeamId": NSNull(), "scoreNotifications": false,
            "highlightNotifications": false, "appearance": "system", "schemaVersion": 1, "updatedAt": stamp]
        try expect(try UserPreferences(data: preferences).favoriteTeamId == nil, "Nullable favorite team")
        expect(UserPreferences().revision == nil, "Missing settings are not presented as persisted")
        var draft = try UserPreferences(data: preferences)
        draft.appearance = "dark"
        try ClientEditGuard.preferences(draft: draft, current: UserPreferences(data: preferences))
        expect(true, "A draft based on the current settings revision may be saved")
        var newerPreferences = preferences; newerPreferences["updatedAt"] = next
        rejects("A stale settings form cannot adopt a newer revision") {
            try ClientEditGuard.preferences(draft: draft, current: UserPreferences(data: newerPreferences))
        }
        rejects("A deleted settings document invalidates an old draft") {
            try ClientEditGuard.preferences(draft: draft, current: UserPreferences())
        }
        rejects("A draft for absent settings cannot overwrite newly provisioned settings") {
            try ClientEditGuard.preferences(draft: UserPreferences(), current: UserPreferences(data: preferences))
        }
        try ClientEditGuard.preferences(draft: UserPreferences(), current: UserPreferences())
        expect(true, "Two missing-settings snapshots allow explicit first-time creation")
        for changes in [["scoreNotifications": 1], ["appearance": "automatic"], ["favoriteTeamId": "529"]] as [[String: Any]] {
            var data = preferences; data.merge(changes) { _, new in new }
            rejects("Private settings field validation") { _ = try UserPreferences(data: data) }
        }
        let saved: [String: Any] = ["targetType": "player", "targetId": "wikidata_Q615", "schemaVersion": 1, "createdAt": stamp]
        try expect(try SavedRecord(id: "player_wikidata_Q615", data: saved, watchlist: false).targetId == "wikidata_Q615", "Deterministic favorite ID")
        rejects("Wrong favorite ID rejected") { _ = try SavedRecord(id: "wrong", data: saved, watchlist: false) }
        rejects("Watchlist cannot target a team") {
            _ = try SavedRecord(id: "wikidata_Q7156", data: ["matchId": "wikidata_Q7156", "schemaVersion": 1, "createdAt": stamp], watchlist: true)
        }
        expect(ClientPresentation.normalized("  MbAPPÉ ") == "mbappe", "Accent-insensitive search")
        expect(ClientPresentation.normalized(" Real   Madrid \t CF ") == "real madrid cf", "Search whitespace matches the backend convention")
        rejects("Missing-information placeholders cannot become public fields") {
            _ = try DocumentFields(data: ["name": "not available"]).text("name")
        }
        expect(!ClientID.uid("test-alice/other"), "UID path injection rejected")
        expect(!ClientID.team("529") && !ClientID.team("wikidata_Q01"), "Provider IDs and malformed IDs rejected")
        expect(!ClientID.team("wikidata_Q615\n"), "No trailing newline in team/player IDs")
        expect(!ClientID.match("match_one\n"), "No trailing newline in match IDs")
        print("Native client model checks passed (\(checks) assertions). Fictional fixtures only; no Firebase calls.")
    }
}

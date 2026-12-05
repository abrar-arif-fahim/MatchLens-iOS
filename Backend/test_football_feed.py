"""Offline integrated feed tests. Synthetic provider-shaped results never leave memory."""

import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from competition_mapping import load_verified_catalog
from convert_api_football_fixture import ReviewRequired
from football_feed import (FootballDataService, LiveMatchEngine, convert_events,
                           project_standings, project_team_details, response_rows)
from football_provider import ProviderError
from test_convert_api_football_fixture import fictional_fixture, VERIFIED_TEAMS
from validate_match_schema import ValidationError, validate_match


def envelope(rows):
    return {"response": copy.deepcopy(rows), "results": len(rows), "errors": [],
            "paging": {"current": 1, "total": 1}}


def fixture(code="FT", *, league=140, season=2026):
    # Exercise the real-source conversion branch with FICTIONAL local values.
    value = fictional_fixture(code)
    value.pop("isDemo")
    value["league"] = {"id": league, "season": season, "name": "Fictional feed test"}
    return value


def review(provider=140, kind="club"):
    return {"providerId": provider, "gender": "men", "level": "senior", "teamKind": kind,
            "evidence": "Fictional independent review assertion for offline tests only."}


class Client:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.budget = SimpleNamespace(remaining={"daily": 100, "minute": 10})

    def get(self, endpoint, parameters):
        self.calls.append((endpoint, copy.deepcopy(parameters)))
        if not self.responses:
            raise AssertionError("Unexpected request or automatic fan-out")
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return copy.deepcopy(result)


class FeedFixtures:
    def setUp(self):
        guard = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No live network in tests"))
        guard.start(); self.addCleanup(guard.stop)
        path = Path(__file__).parent / "output" / "teams_prepared.json"
        self.teams = json.loads(path.read_text(encoding="utf-8"))["teams"]
        self.catalog = load_verified_catalog()
        self.mapping = dict(VERIFIED_TEAMS)
        self.kinds = {identifier: "club" for identifier in self.mapping.values()}

    def service(self, client=None, **changes):
        options = dict(scope_reviews={140: review()}, team_kinds=self.kinds)
        options.update(changes)
        return FootballDataService(client or Client(), self.mapping, self.teams, self.catalog, **options)


class FeedTests(FeedFixtures, unittest.TestCase):
    def test_complete_scoped_identity_to_match_event_and_preview_flow(self):
        from football_identity_sync import build_sync_plan
        from match_service import local_document_reader, preview_matches
        from match_event_service import validate_event
        identity_plan = build_sync_plan("teams", self.teams, {})
        documents = {
            "teams": {entry["documentId"]: entry["data"] for entry in identity_plan["plans"]},
            "competitions": {entry["competitionId"]: entry for entry in self.catalog["competitions"]},
            "matches": {},
        }
        event = {"team": {"id": 529}, "time": {"elapsed": 20, "extra": None},
                 "type": "Goal", "detail": "Fictional integrated test event"}
        client = Client(envelope([fixture()]), envelope([event]), envelope([]))
        service = self.service(client)
        match = service.fixtures(140, 2026)["matches"][0]
        validate_match(match)
        self.assertEqual(match["competitionId"], "competition_la_liga")
        events = service.events(match)
        validate_event(events["events"][0], match, {})
        self.assertIsNone(events["events"][0]["playerId"])
        self.assertFalse(service.details(match, "statistics")["available"])
        plan = preview_matches([match], self.teams, self.catalog, local_document_reader(documents))
        self.assertEqual(plan[0]["operation"], "CREATE")
        documents["matches"][match["matchId"]] = plan[0]["prepared"]["firestoreData"]
        unchanged = preview_matches([match], self.teams, self.catalog, local_document_reader(documents))
        self.assertEqual(unchanged[0]["operation"], "NO CHANGE")
        changed_record = fixture()
        changed_record["goals"]["home"] = changed_record["score"]["fulltime"]["home"] = 3
        changed = service.convert(changed_record)
        updated = preview_matches([changed], self.teams, self.catalog, local_document_reader(documents))
        self.assertEqual(updated[0]["operation"], "UPDATE")
        self.assertEqual(len(client.calls), 3)  # Only explicitly requested services.

    def test_existing_converter_and_reference_validation_are_reused(self):
        for code, finish in [("FT", "regularTime"), ("AET", "extraTime"), ("PEN", "penalties")]:
            with self.subTest(code=code):
                original = fixture(code)
                value = self.service().convert(original)
                validate_match(value)
                self.assertEqual(value["finishType"], finish)
                self.assertEqual(value["competitionId"], "competition_la_liga")
                self.assertEqual(value["homeTeamId"], self.mapping[529])
                self.assertEqual(value["sourceMatchId"], "900001")
                self.assertEqual(original, fixture(code))

    def test_extra_time_and_shootout_are_not_added_to_final_goals(self):
        aet = self.service().convert(fixture("AET"))
        self.assertEqual((aet["homeScore"], aet["regularTimeHomeScore"], aet["extraTimeHomeScore"]), (3, 2, 1))
        penalty = self.service().convert(fixture("PEN"))
        self.assertEqual((penalty["homeScore"], penalty["penaltyHomeScore"]), (1, 5))

    def test_scheduled_nulls_and_live_state(self):
        scheduled = self.service().convert(fixture("NS"))
        self.assertIsNone(scheduled["homeScore"])
        self.assertIsNone(scheduled["regularTimeHomeScore"])
        live = self.service().convert(fixture("2H"))
        self.assertEqual(live["status"], "live")
        self.assertIsNone(live["finishType"])

    def test_season_token_does_not_limit_calendar_year(self):
        record = fixture()
        record["fixture"]["date"] = "2027-01-01T12:00:00Z"
        record["fixture"]["timestamp"] = int(datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp())
        value = self.service().convert(record)
        self.assertEqual(value["season"], "2026")
        self.assertTrue(value["kickoffUtc"].startswith("2027-"))

    def test_excluded_competitions_and_other_seasons_are_rejected_before_fetch(self):
        client = Client()
        service = self.service(client)
        for provider in [143, 667, 556, 2, 32, True, "140"]:
            with self.subTest(provider=provider), self.assertRaises(ValidationError):
                service.fixtures(provider, 2026)
        with self.assertRaises(ValidationError):
            service.fixtures(140, 2024)
        self.assertEqual(client.calls, [])

    def test_mens_senior_classification_requires_explicit_independent_review(self):
        for changes in [{"gender": "women"}, {"level": "youth"}, {"teamKind": "national"}, {"providerId": 39}]:
            evidence = review(); evidence.update(changes)
            client = Client()
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.service(client, scope_reviews={140: evidence}).fixtures(140, 2026)
            self.assertEqual(client.calls, [])
        with self.assertRaises(ValidationError):
            self.service(scope_reviews={}).convert(fixture())

    def test_unknown_team_mapping_or_missing_classification_requires_review(self):
        record = fixture(); record["teams"]["away"]["id"] = 999999
        with self.assertRaises(ValidationError):
            self.service().convert(record)
        with self.assertRaisesRegex(ValidationError, "classification"):
            self.service(team_kinds={}).convert(fixture())

    def test_requested_competition_and_edition_must_match_returned_record(self):
        with self.assertRaises(ValidationError):
            self.service().convert(fixture(), provider_id=39)
        with self.assertRaises(ValidationError):
            self.service().convert(fixture(), season=2022)

    def test_partial_and_duplicate_fixture_results_are_reported(self):
        result = self.service().convert_rows([fixture(), fixture(), None, {"league": []}])
        self.assertEqual(result["returned"], 4)
        self.assertEqual(len(result["matches"]), 1)
        self.assertEqual(len(result["issues"]), 3)

    def test_fixtures_make_one_request_without_detail_fanout(self):
        client = Client(envelope([fixture(), fixture("NS")]))
        result = self.service(client).fixtures(140, 2026, "history")
        self.assertEqual(len(result["matches"]), 1)
        self.assertEqual(client.calls, [("/fixtures", {"league": 140, "season": 2026, "timezone": "UTC"})])

    def test_empty_and_malformed_envelopes_never_invent_data(self):
        self.assertEqual(response_rows(envelope([])), [])
        for invalid in [None, [], {}, {**envelope([]), "errors": {"quota": "fictional restriction"}},
                        {**envelope([]), "results": True}, {**envelope([]), "results": 1},
                        {**envelope([]), "paging": {"current": 1, "total": 2}}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                response_rows(invalid)

    def test_world_cup_uses_national_teams_and_historical_editions(self):
        teams = [{"teamId": "wikidata_Q900001", "wikidataId": "Q900001", "name": "Fictional Nation One",
                  "shortName": "ONE", "country": "Fictionland", "source": "Wikidata"},
                 {"teamId": "wikidata_Q900002", "wikidataId": "Q900002", "name": "Fictional Nation Two",
                  "shortName": "TWO", "country": "Fictionland", "source": "Wikidata"}]
        catalog = copy.deepcopy(self.catalog)
        catalog["competitions"].append({"competitionId": "competition_fictional_world_cup", "name": "Fictional World Cup",
                                        "competitionType": "internationalTournament", "country": None, "region": "World",
                                        "source": "manual", "isDemo": False})
        catalog["providerMappings"].append({"provider": "API-Football", "providerCompetitionId": "1",
            "competitionId": "competition_fictional_world_cup", "status": "verified",
            "verificationEvidence": "Fictional test mapping, never saved as real information.", "verifiedAt": "2026-01-01T00:00:00Z"})
        mapping = {529: teams[0]["teamId"], 541: teams[1]["teamId"]}
        service = FootballDataService(Client(), mapping, teams, catalog, scope_reviews={1: review(1, "national")},
                                      team_kinds={value: "national" for value in mapping.values()})
        for season in [2022, 2026]:
            self.assertEqual(service.convert(fixture(league=1, season=season))["season"], str(season))
        for code in ["NS", "2H"]:
            with self.assertRaisesRegex(ValidationError, "historical"):
                service.convert(fixture(code, league=1))
        service.team_kinds[mapping[529]] = "club"
        with self.assertRaisesRegex(ValidationError, "classification"):
            service.convert(fixture(league=1))

    def test_events_deduplicate_and_preserve_unmapped_player_as_null(self):
        match = self.service().convert(fixture())
        row = {"team": {"id": 529}, "player": {"id": 900001}, "assist": {"id": None},
               "time": {"elapsed": 20, "extra": None}, "type": "Goal", "detail": "Fictional goal"}
        result = convert_events([row, row], match, self.mapping, {}, {})
        self.assertEqual(len(result["events"]), 1)
        self.assertIsNone(result["events"][0]["playerId"])
        self.assertEqual(result["events"][0]["source"], "API-Football")
        self.assertFalse(result["complete"])
        again = convert_events([row], match, self.mapping, {}, {})
        self.assertEqual(result["events"], again["events"])

    def test_event_types_and_unknown_participants(self):
        match = self.service().convert(fixture())
        for kind, detail, expected in [("Card", "Yellow Card", "yellowCard"), ("Card", "Red Card", "redCard"),
                                       ("subst", "Fictional substitution", "substitution")]:
            row = {"team": {"id": 529}, "time": {"elapsed": 45, "extra": 2}, "type": kind, "detail": detail}
            result = convert_events([row], match, self.mapping, {}, {})
            self.assertEqual(result["events"][0]["eventType"], expected)
        row["team"]["id"] = 999999
        self.assertEqual(convert_events([row], match, self.mapping, {}, {})["events"], [])

    def test_null_statistics_and_missing_lineups_are_not_zero_or_rosters(self):
        match = self.service().convert(fixture())
        rows = [{"team": {"id": 529}, "statistics": [{"type": "Fictional possession", "value": None}]}]
        result = project_team_details(rows, match, self.mapping, "statistics")
        self.assertIsNone(result["teams"][0]["statistics"][0]["value"])
        self.assertTrue(result["issues"])
        lineup = project_team_details([{"team": {"id": 529}, "formation": None}], match, self.mapping, "lineups")
        self.assertIsNone(lineup["teams"][0]["startXI"])
        self.assertIsNone(lineup["teams"][0]["formation"])
        self.assertEqual(project_team_details([], match, self.mapping, "statistics")["teams"], [])

    def test_bad_optional_details_are_withheld_without_crashing(self):
        match = self.service().convert(fixture())
        for rows in [[None], [{"team": True}], [{"team": {"id": 529}, "statistics": [None]}],
                     [{"team": {"id": 529}, "statistics": [{"type": "Fictional invalid", "value": float("nan")}]}]]:
            with self.subTest(rows=rows):
                result = project_team_details(rows, match, self.mapping, "statistics")
                self.assertEqual(result["teams"], [])
                self.assertTrue(result["issues"])

    def test_standings_separate_edition_and_require_mapped_teams(self):
        row = {"league": {"id": 140, "season": 2026, "standings": [[
            {"team": {"id": 529}, "rank": 1, "points": None, "group": "Fictional group"}]]}}
        result = project_standings([row], 140, 2026, self.mapping)
        self.assertIsNone(result["rows"][0]["points"])
        self.assertEqual(result["rows"][0]["teamId"], self.mapping[529])
        self.assertTrue(project_standings([row], 140, 2022, self.mapping)["issues"])
        row["league"]["standings"][0][0]["team"]["id"] = 999999
        self.assertEqual(project_standings([row], 140, 2026, self.mapping)["rows"], [])

    def test_boolean_team_ids_do_not_alias_numeric_provider_ids(self):
        match = self.service().convert(fixture())
        # A malicious true must never act as provider team 1.
        alias_mapping = {1: match["homeTeamId"]}
        event = {"team": {"id": True}, "type": "Goal", "detail": "Fictional invalid ID", "time": {"elapsed": 1}}
        self.assertEqual(convert_events([event], match, alias_mapping, {}, {})["events"], [])
        stats = [{"team": {"id": True}, "statistics": []}]
        self.assertEqual(project_team_details(stats, match, alias_mapping, "statistics")["teams"], [])
        standings = [{"league": {"id": 140, "season": 2026, "standings": [[
            {"team": {"id": True}, "rank": 1, "points": 0}]]}}]
        self.assertEqual(project_standings(standings, 140, 2026, alias_mapping)["rows"], [])

    def test_detail_requests_require_valid_provenance_and_are_opt_in(self):
        match = self.service().convert(fixture())
        for invalid in [{}, {**match, "source": "manual"}, {**match, "sourceMatchId": "not_numeric"},
                        {**match, "matchId": "match_unrelated"}]:
            client = Client()
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.service(client).details(invalid, "statistics")
            self.assertEqual(client.calls, [])
        client = Client(envelope([]))
        result = self.service(client).details(match, "statistics")
        self.assertFalse(result["available"])
        self.assertEqual(client.calls, [("/fixtures/statistics", {"fixture": 900001})])

    def test_explicit_events_reuse_configured_verified_player_mapping(self):
        path = Path(__file__).parent / "output" / "players_prepared.json"
        players = json.loads(path.read_text(encoding="utf-8"))["players"]
        target = "wikidata_" + players[0]["wikidataId"]
        row = {"team": {"id": 529}, "player": {"id": 900001}, "time": {"elapsed": 20, "extra": None},
               "type": "Goal", "detail": "Fictional provider event; not a real player's result"}
        client = Client(envelope([row]))
        service = self.service(client, players=players, player_mapping={900001: target})
        result = service.events(service.convert(fixture()))
        self.assertEqual(result["events"][0]["playerId"], target)
        self.assertEqual(len(client.calls), 1)

    def test_reconciliation_has_a_hard_limit_without_pagination(self):
        client = Client()
        with self.assertRaises(ValidationError):
            self.service(client).live_snapshot(list(range(1, 22)))
        self.assertEqual(client.calls, [])

    def test_returned_fixture_id_must_belong_to_reconciliation_request(self):
        value = fixture("2H"); value["fixture"]["id"] = 900002
        client = Client(envelope([value]))
        result = self.service(client).live_snapshot([900001])
        self.assertEqual(result["matches"], [])
        self.assertTrue(result["issues"])
        self.assertEqual(len(client.calls), 1)

    def test_live_query_cannot_accept_world_cup_even_with_an_independent_review(self):
        # A terminal national-tournament result must still stay outside live delivery.
        catalog = copy.deepcopy(self.catalog)
        catalog["competitions"].append({"competitionId": "competition_fictional_world_cup", "name": "Fictional World Cup",
            "competitionType": "internationalTournament", "country": None, "region": "World", "source": "manual", "isDemo": False})
        catalog["providerMappings"].append({"provider": "API-Football", "providerCompetitionId": "1",
            "competitionId": "competition_fictional_world_cup", "status": "verified",
            "verificationEvidence": "Fictional test mapping, never saved as real information.", "verifiedAt": "2026-01-01T00:00:00Z"})
        client = Client(envelope([fixture(league=1)]))
        service = FootballDataService(client, self.mapping, self.teams, catalog,
            scope_reviews={140: review(), 1: review(1, "national")},
            team_kinds={identifier: "national" for identifier in self.mapping.values()})
        result = service.live_snapshot()
        self.assertEqual(result["matches"], [])
        self.assertTrue(any("outside" in issue for issue in result["issues"]))
        self.assertEqual(client.calls[0][1]["live"], "140")

    def test_malformed_registry_is_rejected_before_provider_access(self):
        for changes in [{"scope_reviews": []}, {"team_kinds": []}]:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.service(**changes)

    def test_standings_do_not_mix_club_and_national_team_mappings(self):
        value = {"league": {"id": 140, "season": 2026, "standings": [[
            {"team": {"id": 529}, "rank": 1, "points": 1}]]}}
        client = Client(envelope([value]))
        service = self.service(client, team_kinds={identifier: "national" for identifier in self.mapping.values()})
        try:
            result = service.standings(140, 2026)
        except ValidationError:
            return  # Both explicit rejection and a review-only result are safe.
        self.assertEqual(result["rows"], [])
        self.assertTrue(result["issues"])


class LiveEngineTests(FeedFixtures, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 5, 23, tzinfo=timezone.utc)

    def tick_later(self, engine, seconds=60):
        self.now += timedelta(seconds=seconds)
        return engine.tick()

    def test_live_tick_wait_duplicate_and_finished_reconciliation(self):
        client = Client(envelope([fixture("2H")]), envelope([fixture("2H")]), envelope([fixture()]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        first = engine.tick()
        self.assertEqual(first["changes"][0]["operation"], "CREATE")
        self.assertEqual(engine.tick()["status"], "WAIT")
        self.assertEqual(len(client.calls), 1)
        second = self.tick_later(engine)
        self.assertEqual(second["changes"], [])
        self.assertEqual(client.calls[-1][1]["ids"], "900001")
        final = self.tick_later(engine)
        self.assertEqual(final["changes"][0]["operation"], "UPDATE")
        self.assertEqual(final["changes"][0]["match"]["status"], "finished")
        self.assertEqual(final["activeTracked"], 0)
        self.assertEqual(len(client.calls), 3)

    def test_idle_snapshot_slows_polling_and_makes_one_request(self):
        client = Client(envelope([]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        result = engine.tick()
        self.assertEqual(result["changes"], [])
        self.assertEqual(result["activeTracked"], 0)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(self.tick_later(engine)["status"], "WAIT")

    def test_outage_and_quota_errors_preserve_last_success_and_backoff(self):
        for error in [ProviderError("Fictional outage", status=503), ProviderError("Fictional quota", status=429), OSError("Fictional offline")]:
            with self.subTest(error=type(error).__name__):
                client = Client(envelope([fixture("2H")]), error)
                engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
                first = engine.tick()
                failure = self.tick_later(engine)
                self.assertEqual(failure["status"], "ERROR")
                self.assertEqual(failure["changes"], [])
                self.assertEqual(failure["lastSuccessfulRefreshUtc"], first["lastSuccessfulRefreshUtc"])
                self.assertEqual(len(engine.matches), 1)
                self.assertEqual(self.tick_later(engine)["status"], "WAIT")

    def test_missing_reconciled_fixture_remains_stale_not_silently_finished(self):
        client = Client(envelope([fixture("2H")]), envelope([]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        first = engine.tick()
        result = self.tick_later(engine)
        self.assertEqual(result["status"], "REVIEW REQUIRED")
        self.assertEqual(result["changes"], [])
        self.assertEqual(result["lastSuccessfulRefreshUtc"], first["lastSuccessfulRefreshUtc"])
        self.assertEqual(next(iter(engine.matches.values()))["status"], "live")
        self.assertTrue(any("absent" in issue for issue in result["issues"]))

    def test_unavailable_old_fixture_does_not_starve_new_live_discovery(self):
        client = Client(envelope([fixture("2H")]), envelope([]), envelope([]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        engine.tick()
        self.assertEqual(self.tick_later(engine)["status"], "REVIEW REQUIRED")
        self.tick_later(engine, seconds=900)
        self.assertIn("live", client.calls[-1][1])
        self.assertNotIn("ids", client.calls[-1][1])

    def test_embedded_events_are_deduplicated_across_refreshes_without_fanout(self):
        row = fixture("2H")
        row["events"] = [{"team": {"id": 529}, "time": {"elapsed": 20, "extra": None},
                          "type": "Goal", "detail": "Fictional goal"}]
        client = Client(envelope([row]), envelope([row]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        first = engine.tick()
        self.assertEqual(len(first["eventChanges"]), 1)
        second = self.tick_later(engine)
        self.assertEqual(second["eventChanges"], [])
        self.assertEqual(len(engine.events), 1)
        self.assertEqual([endpoint for endpoint, _ in client.calls], ["/fixtures", "/fixtures"])

    def test_partial_live_snapshot_does_not_apply_partial_mutations(self):
        invalid = fixture("2H"); invalid["teams"]["away"]["id"] = 999999
        client = Client(envelope([fixture("2H"), invalid]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        result = engine.tick()
        self.assertEqual(result["status"], "REVIEW REQUIRED")
        self.assertEqual(result["changes"], [])
        self.assertEqual(engine.matches, {})
        self.assertIsNone(result["lastSuccessfulRefreshUtc"])

    def test_low_daily_budget_slows_polling_without_spending_another_request(self):
        client = Client(envelope([fixture("2H")]))
        client.budget.remaining = {"daily": 1, "minute": 10}
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        result = engine.tick()
        self.assertGreaterEqual(engine.next_refresh, self.now + timedelta(hours=1))
        self.assertEqual(result["status"], "OK")
        self.assertEqual(len(client.calls), 1)

    def test_terminal_match_cannot_regress_to_live(self):
        client = Client(envelope([fixture()]), envelope([fixture("2H")]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        first = engine.tick()
        result = self.tick_later(engine, seconds=900)
        self.assertEqual(result["status"], "REVIEW REQUIRED")
        self.assertEqual(result["changes"], [])
        self.assertEqual(next(iter(engine.matches.values()))["status"], "finished")
        self.assertEqual(result["lastSuccessfulRefreshUtc"], first["lastSuccessfulRefreshUtc"])

    def test_corrected_event_snapshot_requires_review_instead_of_duplicate_goal(self):
        initial = fixture("2H")
        initial["events"] = [{"team": {"id": 529}, "time": {"elapsed": 20, "extra": None},
                              "type": "Goal", "detail": "Fictional goal"}]
        corrected = copy.deepcopy(initial); corrected["events"][0]["time"]["elapsed"] = 21
        client = Client(envelope([initial]), envelope([corrected]))
        engine = LiveMatchEngine(self.service(client), clock=lambda: self.now)
        first = engine.tick()
        original_events = copy.deepcopy(engine.events)
        result = self.tick_later(engine)
        self.assertEqual(result["status"], "REVIEW REQUIRED")
        self.assertEqual(result["eventChanges"], [])
        self.assertEqual(engine.events, original_events)
        self.assertEqual(result["lastSuccessfulRefreshUtc"], first["lastSuccessfulRefreshUtc"])


if __name__ == "__main__":
    unittest.main()

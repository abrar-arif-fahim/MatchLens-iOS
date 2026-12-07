"""Fictional, offline Wikidata query/identity tests; never call a live service."""

import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from discover_football_catalog import (
    CatalogClient, CatalogStopped, checked_reference, discover_page, main,
    prepare_candidate, query_page, relationship, verify_competition,
)
from validate_match_schema import ValidationError


def claim(value):
    return {"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}


def entity(identifier, label, claims=None):
    return {"id": identifier, "type": "item", "labels": {"en": {"value": label}}, "claims": claims or {}}


def time_value(day, precision=11):
    return {"time": "+" + day + "T00:00:00Z", "precision": precision,
            "calendarmodel": "http://www.wikidata.org/entity/Q1985727", "before": 0, "after": 0}


def qualifier(day):
    return {"snaktype": "value", "datavalue": {"value": time_value(day)}}


def reference(scope="laLiga"):
    return {"scope": scope, "competitionWikidataId": "Q100", "expectedCompetitionName": "La Liga",
            "gender": "men", "level": "senior", "evidence": "Fictional independent scope review.",
            "startDate": "2026-08-01", "endDate": "2027-06-01"}


class FakeClient:
    def __init__(self):
        membership = claim({"id": "Q100"})
        membership["qualifiers"] = {"P580": [qualifier("2026-07-01")], "P582": [qualifier("2027-07-01")]}
        roster = claim({"id": "Q201"})
        roster["qualifiers"] = copy.deepcopy(membership["qualifiers"])
        self.entities = {
            "Q100": entity("Q100", "La Liga", {"P31": [claim({"id": "Q400"})]}),
            "Q400": entity("Q400", "association football league"),
            "Q201": entity("Q201", "Fictional FC", {"P31": [claim({"id": "Q476028"})],
                "P17": [claim({"id": "Q99"})], "P118": [membership]}),
            "Q99": entity("Q99", "Spain", {"P31": [claim({"id": "Q600"})]}),
            "Q600": entity("Q600", "sovereign state"),
            "Q301": entity("Q301", "Fictional Player", {"P31": [claim({"id": "Q5"})],
                "P21": [claim({"id": "Q2"})], "P106": [claim({"id": "Q3"})],
                "P569": [claim(time_value("1990-01-02"))], "P27": [claim({"id": "Q99"})],
                "P413": [claim({"id": "Q4"})], "P54": [roster]}),
            "Q5": entity("Q5", "human"), "Q2": entity("Q2", "male"),
            "Q3": entity("Q3", "association football player"), "Q4": entity("Q4", "forward"),
        }
        self.rows = [{"item": {"type": "uri", "value": "http://www.wikidata.org/entity/Q201"}}]
        self.queries = []

    def get_entity(self, identifier):
        if identifier not in self.entities:
            raise ValidationError("Fictional entity unavailable")
        return copy.deepcopy(self.entities[identifier])

    def query(self, query):
        self.queries.append(query)
        return copy.deepcopy(self.rows)


class CatalogTests(unittest.TestCase):
    def test_wrong_scope_name_and_malformed_scope_are_rejected(self):
        for change in [{"expectedCompetitionName": "Other league"}, {"scope": []}]:
            value = reference(); value.update(change)
            with self.assertRaises(ValidationError):
                discover_page(FakeClient(), value)

    def test_direct_player_identity_does_not_accept_a_foreign_league_team(self):
        client = FakeClient()
        client.entities["Q201"]["claims"]["P118"] = [claim({"id": "Q999"})]
        from discover_football_catalog import prepare_candidate
        with self.assertRaises(ValidationError):
            prepare_candidate(client, "Q301", reference(), kind="players", team_id="Q201")

    def setUp(self):
        guard = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("No live network"))
        guard.start(); self.addCleanup(guard.stop)
        self.client = FakeClient()

    def test_default_command_is_offline(self):
        with patch("discover_football_catalog.CatalogClient", side_effect=AssertionError("No client needed")), redirect_stdout(io.StringIO()):
            self.assertEqual(main([]), 0)

    def test_scope_and_review_evidence_are_required(self):
        for mutation in [{"scope": "championsLeague"}, {"gender": "women"}, {"level": "youth"},
                         {"competitionWikidataId": None}, {"evidence": ""}]:
            with self.assertRaises(ValidationError):
                checked_reference(dict(reference(), **mutation))

    def test_competition_name_and_classification_are_verified(self):
        verify_competition(self.client, reference())
        self.client.entities["Q400"]["labels"]["en"]["value"] = "school"
        with self.assertRaisesRegex(ValidationError, "classification"):
            verify_competition(self.client, reference())

    def test_excluded_competition_and_wrong_identity_fail(self):
        for name in ["Women's La Liga", "Different league"]:
            self.client.entities["Q100"]["labels"]["en"]["value"] = name
            with self.assertRaises(ValidationError):
                verify_competition(self.client, reference())

    def test_query_pagination_is_encoded_by_ids_and_never_uses_first_search_hit(self):
        self.client.rows = [{"item": {"value": "http://www.wikidata.org/entity/" + value}}
                            for value in ("Q201", "Q202")]
        page = query_page(self.client, reference(), limit=1)
        self.assertEqual(page["ids"], ["Q201"])
        self.assertEqual(page["nextCursor"], "Q201")
        self.assertTrue(page["hasMore"])
        self.assertIn("p:P118", self.client.queries[0])
        self.assertNotIn("OFFSET", self.client.queries[0])

    def test_duplicate_unordered_wrong_or_nonadvancing_query_ids_fail(self):
        for ids in [["Q201", "Q201"], ["Q202", "Q201"], ["Q1/../../bad"], ["Q201"]]:
            self.client.rows = [{"item": {"value": "http://www.wikidata.org/entity/" + value}} for value in ids]
            with self.assertRaises(ValidationError):
                query_page(self.client, reference(), cursor="Q201", limit=2)

    def test_teams_use_existing_schema_and_stable_ids(self):
        record, links = prepare_candidate(self.client, "Q201", reference())
        self.assertEqual(set(record), {"teamId", "wikidataId", "name", "shortName", "country", "source"})
        self.assertEqual(record["teamId"], "wikidata_Q201")
        self.assertEqual(record["shortName"], record["name"])
        self.assertEqual(links[0]["status"], "VERIFIED")
        self.assertEqual(links[0]["endDate"], "2027-07-01")

    def test_unqualified_relationship_is_review_not_current_roster(self):
        self.client.entities["Q201"]["claims"]["P118"][0].pop("qualifiers")
        record, links = prepare_candidate(self.client, "Q201", reference())
        self.assertEqual(record["source"], "Wikidata")
        self.assertEqual(links[0]["status"], "REVIEW REQUIRED")
        self.assertIsNone(links[0]["startDate"])

    def test_unknown_selected_dates_and_old_relationships_are_not_season_proof(self):
        entity_data = self.client.entities["Q201"]
        for ref in [{key: value for key, value in reference().items() if key != "endDate"},
                    dict(reference(), startDate="2030-01-01", endDate="2030-02-01")]:
            self.assertEqual(relationship(entity_data, "P118", "Q100", ref)[0]["status"], "REVIEW REQUIRED")

    def test_bad_or_deprecated_qualifiers_do_not_verify_relationship(self):
        statement = self.client.entities["Q201"]["claims"]["P118"][0]
        statement["qualifiers"]["P580"][0]["datavalue"]["value"]["precision"] = 9
        self.assertEqual(relationship(self.client.entities["Q201"], "P118", "Q100", reference())[0]["status"], "REVIEW REQUIRED")
        statement["rank"] = "deprecated"
        self.assertIn("missing", relationship(self.client.entities["Q201"], "P118", "Q100", reference())[0]["reason"])

    def test_player_identity_needs_male_human_footballer_and_exact_birth(self):
        record, links = prepare_candidate(self.client, "Q301", reference(), kind="players", team_id="Q201")
        self.assertEqual(record["documentId"], "wikidata_Q301")
        self.assertEqual(record["dateOfBirth"], "1990-01-02")
        self.assertEqual(record["nationality"], "Spain")
        self.assertEqual(links[0]["property"], "P54")
        self.client.entities["Q301"]["claims"].pop("P21")
        with self.assertRaises(ValidationError):
            prepare_candidate(self.client, "Q301", reference(), kind="players", team_id="Q201")

    def test_missing_essential_player_facts_are_separate_failures_not_invented(self):
        self.client.rows = [{"item": {"value": "http://www.wikidata.org/entity/Q301"}}]
        self.client.entities["Q301"]["claims"].pop("P413")
        result = discover_page(self.client, reference(), kind="players", team_id="Q201")
        self.assertEqual(result["records"], [])
        self.assertEqual(len(result["reviewRequired"]), 1)

    def test_page_acknowledgment_precedes_checkpoint_and_snapshot_is_independent(self):
        seen = []
        result = discover_page(self.client, reference(), on_page=lambda data: seen.append(data) or True)
        self.assertEqual(seen[0]["records"][0]["wikidataId"], "Q201")
        self.assertTrue(result["checkpoint"]["complete"])
        self.assertFalse(result["completeRoster"])
        seen[0]["records"].clear()
        self.assertEqual(len(result["records"]), 1)
        with self.assertRaisesRegex(ValidationError, "acknowledged"):
            discover_page(self.client, reference(), on_page=lambda data: False)

    def test_resume_rejects_cross_query_and_never_skips_stopped_identity(self):
        self.client.rows.append({"item": {"value": "http://www.wikidata.org/entity/Q202"}})
        first = discover_page(self.client, reference(), limit=1)
        self.client.rows = [{"item": {"value": "http://www.wikidata.org/entity/Q202"}}]
        self.client.entities["Q202"] = self.client.entities["Q201"]
        # A transport/budget failure on the next entity must leave previous ack unchanged.
        old_get = self.client.get_entity
        self.client.get_entity = lambda identifier: (_ for _ in ()).throw(CatalogStopped("budget")) if identifier == "Q202" else old_get(identifier)
        with self.assertRaises(CatalogStopped):
            discover_page(self.client, reference(), checkpoint=first["checkpoint"], limit=1)
        self.assertEqual(first["checkpoint"]["cursor"], "Q201")
        with self.assertRaises(ValidationError):
            discover_page(self.client, dict(reference(), endDate="2028-01-01"), checkpoint=first["checkpoint"])

    def test_world_cup_requires_an_edition_and_exact_participation(self):
        ref = dict(reference("worldCup2022"), expectedCompetitionName="2022 FIFA World Cup")
        self.client.entities["Q100"] = entity("Q100", "2022 FIFA World Cup", {
            "P31": [claim({"id": "Q401"})], "P1923": [claim({"id": "Q202"})]})
        self.client.entities["Q401"] = entity("Q401", "edition of the FIFA World Cup")
        self.client.entities["Q202"] = entity("Q202", "Fictional national team", {
            "P31": [claim({"id": "Q402"})], "P17": [claim({"id": "Q99"})]})
        self.client.entities["Q402"] = entity("Q402", "men's national association football team")
        verify_competition(self.client, ref)
        record, links = prepare_candidate(self.client, "Q202", ref)
        self.assertEqual(record["country"], "Spain")
        self.assertEqual(links[0]["property"], "P1923")
        self.assertEqual(links[0]["status"], "VERIFIED")
        self.client.entities["Q100"]["claims"].pop("P1923")
        with self.assertRaises(ValidationError):
            prepare_candidate(self.client, "Q202", ref)

    def test_http_budget_cache_encoding_and_timeout(self):
        urls = []
        def opener(request, timeout):
            urls.append((request.full_url, timeout))
            return io.BytesIO(json.dumps({"entities": {"Q201": self.client.entities["Q201"]}}).encode())
        client = CatalogClient(1, opener=opener, pause=lambda seconds: None)
        self.assertEqual(client.get_entity("Q201")["id"], "Q201")
        self.assertEqual(client.get_entity("Q201")["id"], "Q201")
        self.assertEqual(len(urls), 1)
        self.assertEqual(urls[0][1], 30)
        with self.assertRaises(CatalogStopped):
            client.get_entity("Q202")

    def test_http_rate_limit_and_invalid_json_never_retry(self):
        for response in [HTTPError("https://www.wikidata.org", 429, "fictional", {}, None), io.BytesIO(b"invalid")]:
            calls = []
            def opener(request, timeout):
                calls.append(request)
                if isinstance(response, Exception):
                    raise response
                return response
            client = CatalogClient(5, opener=opener, pause=lambda seconds: None)
            with self.assertRaises(CatalogStopped):
                client.get_entity("Q201")
            with self.assertRaises(CatalogStopped):
                client.get_entity("Q202")
            self.assertEqual(len(calls), 1)

    def test_search_only_returns_candidates_with_encoded_parameters(self):
        calls = []
        def opener(request, timeout):
            calls.append(parse_qs(urlparse(request.full_url).query))
            return io.BytesIO(json.dumps({"search": [{"id": "Q201", "label": "Fictional League"}]}).encode())
        rows = CatalogClient(2, opener=opener).search_competition("League & division")
        self.assertEqual(calls[0]["search"], ["League & division"])
        self.assertEqual(rows[0]["status"], "REVIEW REQUIRED")


if __name__ == "__main__":
    unittest.main()

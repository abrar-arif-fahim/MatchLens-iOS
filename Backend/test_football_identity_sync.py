"""Fictional, offline identity/synchronization tests. Never call live services."""

import copy
import json
import unittest
import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from football_identity_sync import (
    build_sync_plan, discover_participants, prepare_wikidata_identity,
    apply_sync_plan, fingerprint, prepare_discovery_batch, sync_checkpoint, verified_mapping, verify_provider_identity,
)
from validate_match_schema import ValidationError


def claim(value, deprecated=False):
    return {"rank": "deprecated" if deprecated else "normal",
            "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}


def entity(identifier, label, claims=None, aliases=(), description=""):
    return {"id": identifier, "type": "item", "labels": {"en": {"value": label}},
            "aliases": {"en": [{"value": value} for value in aliases]},
            "descriptions": {"en": {"value": description}}, "claims": claims or {}}


def entities():
    return {
        "Q900001": entity("Q900001", "Fictional FC", {
            "P31": [claim({"id": "Q476028"})], "P17": [claim({"id": "Q900002"})]},
            aliases=["Fictional Football Club"], description="Fictional senior men's association football club"),
        "Q900002": entity("Q900002", "Fictionland", {"P31": [claim({"id": "Q900007"})]}),
        "Q900007": entity("Q900007", "sovereign state"),
        "Q900003": entity("Q900003", "Fictional Player", {
            "P569": [claim({"time": "+1990-02-20T00:00:00Z", "precision": 11,
                            "calendarmodel": "http://www.wikidata.org/entity/Q1985727"})],
            "P27": [claim({"id": "Q900002"})], "P413": [claim({"id": "Q900004"})]},
            aliases=["Fictionál Player"]),
        "Q900004": entity("Q900004", "forward"),
        "Q900005": entity("Q900005", "Fictionland national football team", {
            "P31": [claim({"id": "Q900006"})], "P17": [claim({"id": "Q900002"})]},
            description="Fictional senior men's national association football team"),
        "Q900006": entity("Q900006", "national association football team"),
    }


def team_reference(national=False):
    return {"wikidataId": "Q900005" if national else "Q900001",
            "expectedName": "Fictionland national football team" if national else "Fictional FC",
            "expectedCountry": "Fictionland", "countryWikidataId": "Q900002", "shortName": "FIC",
            "teamKind": "national" if national else "club", "gender": "men", "level": "senior",
            "evidence": "Fictional independently reviewed identity evidence; test only"}


def player_reference():
    return {"wikidataId": "Q900003", "expectedName": "Fictionál Player",
            "expectedDateOfBirth": "1990-02-20", "evidence": "Fictional identity review; test only"}


def scope_review(competition_id=39):
    return {"providerId": competition_id, "gender": "men", "level": "senior",
            "teamKind": "national" if competition_id == 1 else "club", "evidence": "Fictional independent review; test only"}


def player_row(identifier, name="Fictional Player"):
    return {"player": {"id": identifier, "name": name, "birth": {"date": "1990-02-20"},
                       "nationality": "Fictionland", "photo": "https://example.invalid/never-copied.jpg"},
            "statistics": [{"team": {"id": 99001}, "games": {"appearences": 10}}]}


def team_row(identifier, national=False, name="Fictional FC"):
    return {"team": {"id": identifier, "name": name, "country": "Fictionland", "national": national,
                     "logo": "https://example.invalid/never-copied.jpg"}}


def envelope(rows, page=1, total=1):
    return {"response": rows, "results": len(rows), "errors": [], "paging": {"current": page, "total": total}}


class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def get(self, endpoint, parameters):
        self.calls.append((endpoint, parameters))
        result = self.pages.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class IdentityDiscoveryTests(unittest.TestCase):
    def test_paginated_players_resume_without_provider_data_checkpoint(self):
        client = FakeClient([envelope([player_row(99001)], 1, 2), envelope([player_row(99002)], 2, 2)])
        first = discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), max_pages=1)
        self.assertFalse(first["complete"])
        self.assertEqual(first["countsThisRun"], 1)
        checkpoint = copy.deepcopy(first["checkpoint"])
        second = discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), checkpoint=checkpoint)
        self.assertEqual(second["countsThisRun"], 1)
        self.assertEqual(second["seenCount"], 2)
        self.assertTrue(second["complete"])
        self.assertEqual(first["checkpoint"], checkpoint)
        self.assertEqual(client.calls[1][1]["page"], 2)
        for forbidden in ["Fictional Player", "nationality", "photo", "statistics", "1990-02-20"]:
            self.assertNotIn(forbidden, json.dumps(checkpoint))
        self.assertNotIn("team", second["records"][0])  # No invented current affiliation.

    def test_completed_checkpoint_makes_no_more_requests(self):
        client = FakeClient([envelope([team_row(99001)])])
        result = discover_participants(client, 39, 2026, scope_review=scope_review())
        resumed = discover_participants(client, 39, 2026, scope_review=scope_review(), checkpoint=result["checkpoint"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(resumed["countsThisRun"], 0)

    def test_progress_callback_survives_later_quota_failure(self):
        saved, consumed = [], []
        client = FakeClient([envelope([player_row(99001)], 1, 2), ValidationError("Quota exhausted")])
        with self.assertRaises(ValidationError):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), on_checkpoint=saved.append,
                                  on_page=lambda rows: (consumed.extend(rows), True)[1])
        self.assertEqual(saved[0]["nextPage"], 2)
        self.assertEqual(saved[0]["seenProviderIds"], [99001])
        self.assertNotIn("records", saved[0])
        self.assertEqual(consumed[0]["providerId"], 99001)
        resumed = discover_participants(FakeClient([envelope([player_row(99002)], 2, 2)]), 39, 2026, kind="players",
            scope_review=scope_review(), checkpoint=saved[0], on_checkpoint=saved.append,
            on_page=lambda rows: (consumed.extend(rows), True)[1])
        self.assertTrue(resumed["complete"])
        self.assertEqual([row["providerId"] for row in consumed], [99001, 99002])

    def test_checkpoints_cannot_skip_unacknowledged_page_work(self):
        client = FakeClient([envelope([player_row(99001)])])
        saved = []
        with self.assertRaisesRegex(ValidationError, "consumer acknowledgement"):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), on_checkpoint=saved.append)
        self.assertEqual(client.calls, [])
        with self.assertRaisesRegex(ValidationError, "did not acknowledge"):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(),
                                  on_checkpoint=saved.append, on_page=lambda rows: False)
        self.assertEqual(saved, [])

    def test_duplicate_provider_ids_do_not_inflate_counts(self):
        client = FakeClient([envelope([player_row(99001), player_row(99001)], 1, 2),
                             envelope([player_row(99001), player_row(99002)], 2, 2)])
        result = discover_participants(client, 39, 2026, kind="players", scope_review=scope_review())
        self.assertEqual(result["seenCount"], 2)
        self.assertEqual(result["duplicateCount"], 2)

    def test_conflicting_duplicates_require_review(self):
        client = FakeClient([envelope([player_row(99001), player_row(99001, "Different Fictional Person")])])
        with self.assertRaisesRegex(ValidationError, "conflicting duplicate"):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review())

    def test_conflicting_identity_on_resumed_page_requires_review(self):
        client = FakeClient([envelope([player_row(99001)], 1, 2),
                             envelope([player_row(99001, "Different Fictional Player")], 2, 2)])
        first = discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), max_pages=1)
        with self.assertRaisesRegex(ValidationError, "conflicting duplicate"):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review(), checkpoint=first["checkpoint"])

    def test_no_scope_or_excluded_competition_rejected_before_requests(self):
        client = FakeClient([])
        for competition, review in [(39, None), (143, scope_review(143)), (1, scope_review())]:
            with self.assertRaises(ValidationError):
                discover_participants(client, competition, 2026, scope_review=review)
        self.assertEqual(client.calls, [])

    def test_world_cup_requires_national_teams(self):
        client = FakeClient([envelope([team_row(99001, national=True, name="Fictionland")])])
        result = discover_participants(client, 1, 2022, scope_review=scope_review(1))
        self.assertTrue(result["records"][0]["national"])
        with self.assertRaisesRegex(ValidationError, "club/national"):
            discover_participants(FakeClient([envelope([team_row(99001)])]), 1, 2026, scope_review=scope_review(1))

    def test_unavailable_birth_remains_null_not_zero_or_fabricated(self):
        result = discover_participants(FakeClient([envelope([{"player": {"id": 99001, "name": "Fictional Player"}}])]),
                                       39, 2026, kind="players", scope_review=scope_review())
        self.assertIsNone(result["records"][0]["dateOfBirth"])

    def test_checkpoint_cannot_change_season_endpoint_or_page(self):
        result = discover_participants(FakeClient([envelope([player_row(99001)], 1, 2)]),
                                       39, 2026, kind="players", scope_review=scope_review(), max_pages=1)
        checkpoint = result["checkpoint"]
        for bad in [dict(checkpoint, nextPage=True), dict(checkpoint, complete=True),
                    dict(checkpoint, seenProviderIds=[[]]), dict(checkpoint, totalPages=0),
                    dict(checkpoint, nextPage=1001, complete=True), dict(checkpoint, totalPages=None)]:
            with self.assertRaises(ValidationError):
                discover_participants(FakeClient([]), 39, 2026, kind="players", scope_review=scope_review(), checkpoint=bad)
        with self.assertRaises(ValidationError):
            discover_participants(FakeClient([]), 1, 2022, kind="players", scope_review=scope_review(1), checkpoint=checkpoint)

    def test_invalid_or_changing_pagination_not_acknowledged(self):
        for bad in [envelope([], 1, 2), envelope([team_row(99001)], 1, 2),
                    dict(envelope([]), errors=["denied"]), dict(envelope([]), results=True)]:
            with self.assertRaises(ValidationError):
                discover_participants(FakeClient([bad]), 39, 2026, scope_review=scope_review())
        client = FakeClient([envelope([player_row(99001)], 1, 2), envelope([player_row(99002)], 2, 3)])
        with self.assertRaisesRegex(ValidationError, "pagination changed"):
            discover_participants(client, 39, 2026, kind="players", scope_review=scope_review())


class WikidataIdentityTests(unittest.TestCase):
    def setUp(self):
        self.items = entities()
        self.calls = []

    def get(self, identifier):
        self.calls.append(identifier)
        return copy.deepcopy(self.items[identifier])

    def test_club_uses_cc0_fields_and_direct_classification_without_other_branches(self):
        self.items["Q900001"]["claims"]["P31"].append(claim({"id": "Q999999"}))
        record = prepare_wikidata_identity("teams", team_reference(), self.get)
        self.assertEqual(record["teamId"], "wikidata_Q900001")
        self.assertEqual(record["source"], "Wikidata")
        self.assertEqual(len(record), 6)
        self.assertNotIn("Q999999", self.calls)

    def test_national_identity_does_not_pass_as_club(self):
        national = prepare_wikidata_identity("teams", team_reference(True), self.get)
        self.assertEqual(national["wikidataId"], "Q900005")
        reference = team_reference(True)
        reference["teamKind"] = "club"
        with self.assertRaises(ValueError):
            prepare_wikidata_identity("teams", reference, self.get)

    def test_player_alias_accent_exact_birthdate_and_cache(self):
        record = prepare_wikidata_identity("players", player_reference(), self.get)
        self.assertEqual(record["name"], "Fictional Player")
        self.assertEqual(record["nationality"], "Fictionland")
        self.assertEqual(record["position"], "forward")
        self.assertEqual(record["dateOfBirth"], "1990-02-20")
        self.assertEqual(len(self.calls), len(set(self.calls)))
        with self.assertRaisesRegex(ValidationError, "birth-date"):
            prepare_wikidata_identity("players", dict(player_reference(), expectedDateOfBirth="1990-02-21"), self.get)

    def test_name_or_country_or_missing_review_cannot_be_silently_corrected(self):
        for change in [{"expectedName": "Another Fictional FC"}, {"expectedCountry": "Differentland"},
                       {"gender": "women"}, {"evidence": ""}]:
            with self.assertRaises(ValueError):
                prepare_wikidata_identity("teams", dict(team_reference(), **change), self.get)

    def test_womens_youth_deprecated_and_redirected_entities_require_review(self):
        for description in ["Women's association football club", "Under18 youth team", "Reserve football club"]:
            self.items["Q900001"]["descriptions"]["en"]["value"] = description
            with self.assertRaises(ValueError):
                prepare_wikidata_identity("teams", team_reference(), self.get)
        self.items = entities()
        self.items["Q900001"]["claims"]["P31"][0]["rank"] = "deprecated"
        with self.assertRaises(ValueError):
            prepare_wikidata_identity("teams", team_reference(), self.get)
        self.items = entities()
        self.items["Q900001"]["redirect"] = True
        with self.assertRaises(ValidationError):
            prepare_wikidata_identity("teams", team_reference(), self.get)


class MappingAndSyncTests(unittest.TestCase):
    def setUp(self):
        items = entities()
        self.team = prepare_wikidata_identity("teams", team_reference(), items.__getitem__)
        self.player = prepare_wikidata_identity("players", player_reference(), items.__getitem__)

    def mapping(self):
        return verify_provider_identity("teams", {"providerId": 99001, "name": "Fictional Football Club",
            "country": "Fictionland", "national": False}, self.team, "Fictional manual identity review", team_kind="club")

    def test_verified_mapping_kept_separate_from_wikidata_record(self):
        mapping = self.mapping()
        self.assertEqual(verified_mapping([mapping], "teams"), {99001: "wikidata_Q900001"})
        self.assertNotIn("providerId", self.team)
        self.assertEqual(mapping["teamKind"], "club")

    def test_unknown_ambiguous_or_duplicate_mappings_not_guessed(self):
        self.assertEqual(verified_mapping([], "teams"), {})
        for entries in [[self.mapping(), self.mapping()], [dict(self.mapping(), status="pending")],
                        [dict(self.mapping(), documentId="529")], [dict(self.mapping(), teamKind=None)]]:
            with self.assertRaises(ValidationError):
                verified_mapping(entries, "teams")
        with self.assertRaises(ValidationError):
            verify_provider_identity("teams", {"providerId": 99001, "name": "Other FC", "country": "Fictionland",
                                               "national": False}, self.team, "Fictional manual review", team_kind="club")

    def test_player_mapping_needs_exact_birth_and_nationality(self):
        summary = {"providerId": 99002, "name": "Fictionál Player", "dateOfBirth": "1990-02-20", "nationality": "Fictionland"}
        mapped = verify_provider_identity("players", summary, self.player, "Fictional reviewed identity")
        self.assertEqual(verified_mapping([mapped], "players"), {99002: "wikidata_Q900003"})
        for change in [{"dateOfBirth": None}, {"dateOfBirth": "1990-02-21"}, {"nationality": "Differentland"}]:
            with self.assertRaises(ValidationError):
                verify_provider_identity("players", dict(summary, **change), self.player, "Fictional reviewed identity")

    def test_create_update_no_change_and_hash_only_checkpoint(self):
        identifier = self.team["teamId"]
        created = build_sync_plan("teams", [self.team], {})
        self.assertEqual(created["counts"]["CREATE"], 1)
        existing = dict(self.team, extraExistingField="preserve this")
        unchanged = build_sync_plan("teams", [self.team], {identifier: existing})
        self.assertEqual(unchanged["counts"]["NO CHANGE"], 1)
        changed = build_sync_plan("teams", [dict(self.team, shortName="FFC")], {identifier: existing})
        self.assertEqual(changed["counts"]["UPDATE"], 1)
        self.assertEqual(changed["plans"][0]["changedFields"], ["shortName"])
        self.assertNotIn("extraExistingField", changed["plans"][0]["data"])
        self.assertEqual(existing["shortName"], "FIC")
        checkpoint = sync_checkpoint(created, {identifier: existing})
        self.assertEqual(checkpoint["verifiedCount"], 1)
        self.assertEqual(checkpoint["writesPerformed"], 0)
        self.assertNotIn("Fictional FC", json.dumps(checkpoint))
        with self.assertRaises(ValidationError):
            sync_checkpoint(created, {})

    def test_large_valid_cc0_list_and_duplicate_prevention(self):
        records = [dict(self.team, teamId=f"wikidata_Q{990000 + index}", wikidataId=f"Q{990000 + index}") for index in range(1, 51)]
        plan = build_sync_plan("teams", records, {})
        self.assertEqual(plan["counts"]["CREATE"], 50)
        self.assertEqual(plan["writesPerformed"], 0)
        with self.assertRaises(ValidationError):
            build_sync_plan("teams", records + [records[0]], {})

    def test_provider_fields_and_incomplete_cc0_records_are_rejected(self):
        for record in [dict(self.team, apiFootballId=99001), dict(self.team, source="API-Football"),
                       {key: value for key, value in self.team.items() if key != "country"}]:
            with self.assertRaises(ValidationError):
                build_sync_plan("teams", [record], {})
        self.assertEqual(build_sync_plan("players", [self.player], {})["plans"][0]["data"].keys(),
                         set(self.player) - {"documentId"})

    def test_discovery_to_wikidata_to_mapping_to_incremental_sync_plan(self):
        items = entities()
        discovered = discover_participants(FakeClient([envelope([team_row(99001), team_row(99002, name="Unknown FC")])]),
                                           39, 2026, scope_review=scope_review())
        joined = prepare_discovery_batch(discovered, {99001: team_reference()}, items.__getitem__, {})
        self.assertEqual(joined["discoveredThisRun"], 2)
        self.assertEqual(joined["validatedThisRun"], 1)
        self.assertEqual(joined["reviewRequiredThisRun"], 1)
        self.assertEqual(joined["syncPlan"]["counts"]["CREATE"], 1)
        self.assertEqual(verified_mapping(joined["mappings"], "teams"), {99001: "wikidata_Q900001"})
        self.assertNotIn("providerId", joined["records"][0])
        again = prepare_discovery_batch(discovered, {99001: team_reference()}, items.__getitem__, {self.team["teamId"]: self.team})
        self.assertEqual(again["syncPlan"]["counts"]["NO CHANGE"], 1)
        self.assertEqual(again["writesPerformed"], 0)

    def test_join_does_not_accept_conflicting_provider_reference(self):
        items = entities()
        discovery = {"kind": "players", "records": [{"providerId": 99001, "name": "Fictional Player",
            "dateOfBirth": None, "nationality": "Fictionland"}]}
        joined = prepare_discovery_batch(discovery, {99001: player_reference()}, items.__getitem__, {})
        self.assertEqual(joined["validatedThisRun"], 0)
        self.assertEqual(joined["syncPlan"]["plans"], [])

    def test_ambiguous_mappings_exclude_all_candidates_not_just_the_last(self):
        items = entities()
        discovery = {"kind": "players", "records": [
            {"providerId": identifier, "name": "Fictional Player", "dateOfBirth": "1990-02-20", "nationality": "Fictionland"}
            for identifier in (99001, 99002)]}
        joined = prepare_discovery_batch(discovery, {99001: player_reference(), 99002: player_reference()}, items.__getitem__, {})
        self.assertEqual(joined["validatedThisRun"], 0)
        self.assertEqual(joined["reviewRequiredThisRun"], 2)
        self.assertEqual(joined["mappings"], [])


class MemoryIdentityStore:
    """Atomic, isolated store fake: no Firebase initialization or network calls."""
    def __init__(self, documents=None):
        self.documents = copy.deepcopy(documents or {})
        self.transaction_calls, self.read_calls, self.committed_sets = 0, 0, 0
        self.events = []

    def read(self, collection, identifier):
        self.read_calls += 1
        return copy.deepcopy(self.documents.get((collection, identifier)))

    def transaction(self, callback):
        self.transaction_calls += 1
        staged = copy.deepcopy(self.documents)
        owner = self

        class Transaction:
            writes = 0

            def read(self, collection, identifier):
                if self.writes:
                    raise AssertionError("Read after queued write")
                owner.events.append("read")
                return copy.deepcopy(staged.get((collection, identifier)))

            def set(self, collection, identifier, data, *, merge):
                assert merge is True
                self.writes += 1
                owner.events.append("set")
                staged.setdefault((collection, identifier), {}).update(copy.deepcopy(data))

        transaction = Transaction()
        callback(transaction)
        self.documents = staged
        self.committed_sets += transaction.writes


class AtomicIdentityApplyTests(unittest.TestCase):
    def setUp(self):
        items = entities()
        team = prepare_wikidata_identity("teams", team_reference(), items.__getitem__)
        self.records = [dict(team, teamId=f"wikidata_Q90000{index}", wikidataId=f"Q90000{index}") for index in (1, 2, 3)]
        self.existing = {
            "wikidata_Q900002": dict(self.records[1], shortName="OLD", unrelated="preserved"),
            "wikidata_Q900003": self.records[2],
        }
        self.store = MemoryIdentityStore({("teams", key): value for key, value in self.existing.items()})
        self.plan = build_sync_plan("teams", self.records, self.existing)

    def test_default_and_cancellation_issue_no_store_calls(self):
        self.assertEqual(apply_sync_plan(self.plan, self.store)["status"], "DRY RUN ONLY")
        for answer in [None, "yes", "YES ", True, "NO"]:
            result = apply_sync_plan(self.plan, self.store, apply=True, confirm=lambda prompt: answer)
            self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(self.store.transaction_calls, 0)
        self.assertEqual(self.store.read_calls, 0)
        self.assertEqual(self.store.committed_sets, 0)

    def test_confirmed_atomic_create_update_preserves_unrelated_data_and_counts_readbacks(self):
        result = apply_sync_plan(self.plan, self.store, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual((result["CREATED"], result["UPDATED"], result["SKIPPED"], result["FAILED"], result["VERIFIED"]),
                         (1, 1, 1, 0, 3))
        self.assertEqual(self.store.events, ["read", "read", "read", "set", "set"])
        self.assertEqual(self.store.documents[("teams", "wikidata_Q900002")]["unrelated"], "preserved")
        self.assertEqual(self.store.read_calls, 3)
        self.assertEqual(self.store.committed_sets, 2)

    def test_conflict_cancels_the_entire_batch_before_queued_writes(self):
        self.store.documents[("teams", "wikidata_Q900003")]["unrelatedNewField"] = "newer developer edit"
        before = copy.deepcopy(self.store.documents)
        with self.assertRaisesRegex(ValidationError, "CONFLICT"):
            apply_sync_plan(self.plan, self.store, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(self.store.documents, before)
        self.assertEqual(self.store.committed_sets, 0)
        self.assertNotIn("set", self.store.events)

    def test_all_no_change_is_idempotent_after_a_new_preview(self):
        apply_sync_plan(self.plan, self.store, apply=True, confirm=lambda prompt: "YES")
        current = {identifier: self.store.read("teams", identifier) for identifier in [row["teamId"] for row in self.records]}
        again = build_sync_plan("teams", self.records, current)
        count = self.store.transaction_calls
        result = apply_sync_plan(again, self.store, apply=True, confirm=lambda prompt: self.fail("No confirmation needed"))
        self.assertEqual(result["status"], "NO CHANGE")
        self.assertEqual(result["SKIPPED"], 3)
        self.assertEqual(self.store.transaction_calls, count)

    def test_validation_precedes_confirmation_or_any_store_operation(self):
        for change in [{"collection": "matches"}, {"operation": []},
                       {"data": dict(self.records[0], apiFootballId=99001)}, {"documentId": "incorrect"}]:
            invalid = copy.deepcopy(self.plan)
            invalid["plans"][0].update(change)
            with self.assertRaises(ValidationError):
                apply_sync_plan(invalid, self.store, apply=True, confirm=lambda prompt: self.fail("Should validate first"))
        invalid = copy.deepcopy(self.plan)
        invalid["plans"].append(invalid["plans"][0])
        with self.assertRaises(ValidationError):
            apply_sync_plan(invalid, self.store, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(self.store.transaction_calls, 0)

    def test_batch_limit_and_player_document_id_cannot_be_written_as_an_extra_field(self):
        too_many = {"plans": [self.plan["plans"][0]] * 101}
        with self.assertRaises(ValidationError):
            apply_sync_plan(too_many, self.store)
        items = entities()
        player = prepare_wikidata_identity("players", player_reference(), items.__getitem__)
        plan = build_sync_plan("players", [player], {})
        plan["plans"][0]["data"]["documentId"] = player["documentId"]
        plan["plans"][0]["proposedHash"] = fingerprint(plan["plans"][0]["data"])
        with self.assertRaisesRegex(ValidationError, "six managed"):
            apply_sync_plan(plan, self.store, apply=True, confirm=lambda prompt: "YES")

    def test_readback_failure_does_not_claim_rollback_or_repeat_writes(self):
        def unavailable(collection, identifier):
            raise OSError("Fictional connection failure")
        self.store.read = unavailable
        result = apply_sync_plan(self.plan, self.store, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(result["status"], "COMMITTED; READ-BACK REVIEW REQUIRED")
        self.assertEqual((result["CREATED"], result["UPDATED"], result["FAILED"], result["VERIFIED"]), (1, 1, 3, 0))
        self.assertEqual(self.store.transaction_calls, 1)
        self.assertEqual(self.store.committed_sets, 2)

    def test_invalid_cli_file_never_initializes_firebase(self):
        from sync_wikidata_identities import main
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fictional.json"
            path.write_text(json.dumps({"teams": [dict(self.records[0], providerData="not allowed")]}), encoding="utf-8")
            with patch("sync_wikidata_identities.get_firestore_client", side_effect=AssertionError("No Firebase allowed")):
                with redirect_stdout(io.StringIO()) as output:
                    code = main(["--kind", "teams", "--input", str(path), "--apply"])
            self.assertEqual(code, 1)
            self.assertIn("No writes were requested", output.getvalue())

    def test_firestore_adapter_verifies_versions_and_uses_one_attempt_merge_transaction(self):
        from sync_wikidata_identities import FirestoreIdentityStore
        from types import SimpleNamespace
        documents = copy.deepcopy(self.existing)
        versions = {identifier: 1 for identifier in documents}
        queued, attempts = [], []

        class Reference:
            def __init__(self, identifier):
                self.identifier = identifier

            def get(self, **kwargs):
                identifier = self.identifier
                return SimpleNamespace(exists=identifier in documents, update_time=versions.get(identifier),
                                       to_dict=lambda: copy.deepcopy(documents.get(identifier)))

        class Transaction:
            def set(self, reference, data, merge=False):
                assert merge is True
                queued.append((reference.identifier, copy.deepcopy(data)))

        class Database:
            def collection(self, name):
                self.assert_name = name
                return SimpleNamespace(document=Reference)

            def transaction(self, max_attempts):
                attempts.append(max_attempts)
                return Transaction()

        def transactional(function):
            def run(active):
                function(active)
                for identifier, data in queued:
                    documents.setdefault(identifier, {}).update(data)
                    versions[identifier] = versions.get(identifier, 0) + 1
            return run

        store = FirestoreIdentityStore(Database(), "teams", [row["teamId"] for row in self.records])
        current = {row["teamId"]: store.read("teams", row["teamId"]) for row in self.records}
        plan = build_sync_plan("teams", self.records, current)
        with patch("sync_wikidata_identities.firestore.transactional", transactional):
            result = apply_sync_plan(plan, store, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(result["VERIFIED"], 3)
        self.assertEqual(len(queued), 2)
        self.assertEqual(attempts, [1])
        self.assertEqual(documents["wikidata_Q900002"]["unrelated"], "preserved")
        with self.assertRaises(ValidationError):
            store.reference("users", "test-user")

        # A rewrite to identical content is still a version conflict.
        queued.clear()
        stale = FirestoreIdentityStore(Database(), "teams", [row["teamId"] for row in self.records])
        prior = {row["teamId"]: stale.read("teams", row["teamId"]) for row in self.records}
        changed_record = dict(self.records[0], shortName="NEW")
        update = build_sync_plan("teams", [changed_record], prior)
        versions[changed_record["teamId"]] += 1
        with patch("sync_wikidata_identities.firestore.transactional", transactional):
            with self.assertRaisesRegex(ValidationError, "version changed"):
                apply_sync_plan(update, stale, apply=True, confirm=lambda prompt: "YES")
        self.assertEqual(queued, [])


if __name__ == "__main__":
    unittest.main()

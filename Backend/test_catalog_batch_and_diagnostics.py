"""Offline importer diagnostics and durable bulk preparation regressions."""

import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from unittest.mock import Mock

import sync_wikidata_identities as sync
import prepare_catalog_batch as batch
from discover_football_catalog import CatalogClient, CatalogStopped
from test_football_catalog import FakeClient, entity, claim
from validate_match_schema import ValidationError


class DiagnosticTests(unittest.TestCase):
    def run_cli(self, path):
        with redirect_stdout(io.StringIO()) as output:
            code = sync.main(["--kind", "teams", "--input", str(path)])
        return code, output.getvalue()

    def test_missing_file_is_not_reported_as_missing_credentials(self):
        with patch.object(sync, "get_firestore_client", side_effect=AssertionError("No Firebase")):
            code, output = self.run_cli("no-such-catalog-test-file.json")
        self.assertEqual(code, 1)
        self.assertIn("INPUT FILE MISSING", output)
        self.assertNotIn("CREDENTIAL CONFIGURATION FAILED", output)

    def test_invalid_json_and_duplicate_fields_do_not_print_raw_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            for value, expected in [("{SENSITIVE_MARKER", "INVALID INPUT JSON"), ('{"teams":[],"teams":[]}', "VALIDATION/CONFLICT")]:
                path.write_text(value)
                code, output = self.run_cli(path)
                self.assertEqual(code, 1)
                self.assertIn(expected, output)
                self.assertNotIn("SENSITIVE_MARKER", output)

    def test_missing_credentials_is_precise_and_does_not_initialize_sdk(self):
        path = Path(__file__).parent / "output" / "teams_prepared.json"
        with patch.dict(os.environ, {}, clear=True), patch.object(sync, "get_firestore_client", side_effect=AssertionError("No Firebase")):
            code, output = self.run_cli(path)
        self.assertEqual(code, 1)
        self.assertIn("INPUT VALID", output)
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS is not set", output)

    def test_wrong_credential_project_cannot_read_firestore(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credential.json"
            path.write_text(json.dumps({"type": "service_account", "project_id": "wrong-project", "private_key": "SENSITIVE_MARKER"}))
            with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(path)}), patch.object(sync, "get_firestore_client", side_effect=AssertionError("No Firebase")):
                code, output = self.run_cli(Path(__file__).parent / "output" / "teams_prepared.json")
            self.assertEqual(code, 1)
            self.assertIn("PROJECT CHECK FAILED", output)
            self.assertNotIn("SENSITIVE_MARKER", output)
            self.assertNotIn(str(path), output)

    def test_wrong_initialized_client_is_blocked_before_document_read(self):
        with patch.object(sync, "check_firebase_configuration", return_value="matchlens-test"), patch.object(sync, "get_firestore_client", return_value=SimpleNamespace(project="other-project")):
            code, output = self.run_cli(Path(__file__).parent / "output" / "teams_prepared.json")
        self.assertEqual(code, 1)
        self.assertIn("PROJECT CHECK FAILED", output)

    def test_ios_plist_is_not_an_admin_credential(self):
        with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(Path(__file__).parent.parent / "GoogleService-Info.plist")}):
            code, output = self.run_cli(Path(__file__).parent / "output" / "teams_prepared.json")
        self.assertEqual(code, 1)
        self.assertIn("iOS client only", output)

    def test_bad_credential_json_is_not_echoed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key.json"
            path.write_text("SENSITIVE_MARKER invalid credential")
            with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": str(path)}):
                code, output = self.run_cli(Path(__file__).parent / "output" / "teams_prepared.json")
            self.assertEqual(code, 1)
            self.assertIn("CREDENTIAL CONFIGURATION FAILED", output)
            self.assertNotIn("SENSITIVE_MARKER", output)

    def test_changed_input_after_preview_cancels_before_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_bytes((Path(__file__).parent / "output" / "teams_prepared.json").read_bytes())
            store = Mock(); store.read.return_value = None
            def change_input(prompt):
                path.write_text('{"teams":[]}', encoding="utf-8")
                return "YES"
            with patch.object(sync, "check_firebase_configuration", return_value="matchlens-test"), patch.object(sync, "get_firestore_client", return_value=SimpleNamespace(project="matchlens-test")), patch.object(sync, "FirestoreIdentityStore", return_value=store), patch("builtins.input", side_effect=change_input), redirect_stdout(io.StringIO()) as output:
                code = sync.main(["--kind", "teams", "--input", str(path), "--apply"])
            self.assertEqual(code, 1)
            self.assertIn("Input file changed since preview", output.getvalue())
            store.transaction.assert_not_called()


class EntityBatchTests(unittest.TestCase):
    def test_batch_cache_reuses_valid_entities_and_excludes_redirects(self):
        response = {"entities": {"Q201": entity("Q201", "Fictional FC"),
                                 "Q202": {"id": "Q202", "redirect": "Q203"}}}
        opener = Mock(side_effect=lambda *a, **k: io.BytesIO(json.dumps(response).encode()))
        client = CatalogClient(1, opener=opener)
        self.assertEqual(set(client.get_entities(["Q201", "Q202", "Q201"])), {"Q201"})
        self.assertEqual(set(client.get_entities(["Q201"])), {"Q201"})
        opener.assert_called_once()
        self.assertNotIn("Q202", client.entities)

    def test_title_lookup_does_not_guess_an_id_for_missing_article(self):
        response = {"entities": {"-1": {"site": "enwiki", "title": "Fictional missing title", "missing": ""}}}
        opener = Mock(side_effect=lambda *a, **k: io.BytesIO(json.dumps(response).encode()))
        client = CatalogClient(1, opener=opener)
        self.assertEqual(client.get_entities_by_titles(["Fictional missing title"]), [])
        self.assertEqual(client.entities, {})
        with self.assertRaises(CatalogStopped):
            client.get_entities_by_titles(["Fictional missing title"])
        opener.assert_called_once()


class BatchClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.requests_used = 0
        self.max_requests = 100

    def search_competition(self, name):
        return [{"wikidataId": "Q100", "label": "La Liga"}]

    def get_entities(self, identifiers):
        return {key: copy.deepcopy(self.entities[key]) for key in identifiers if key in self.entities}

    def query(self, query):
        self.queries.append(query)
        value = "Q301" if "p:P54" in query else "Q201"
        return [{"item": {"value": "http://www.wikidata.org/entity/" + value}}]


class BulkPreparationTests(unittest.TestCase):
    def setUp(self):
        quiet = redirect_stdout(io.StringIO())
        quiet.__enter__(); self.addCleanup(quiet.__exit__, None, None, None)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "out"
        self.cache = Path(self.directory.name) / "cache.json"
        self.scope_patch = patch.object(batch, "SCOPES", {"laLiga": ("La Liga", "Spain", "club")})
        self.scope_patch.start(); self.addCleanup(self.scope_patch.stop)

    def test_real_pipeline_contract_creates_exact_prepared_files_without_firestore(self):
        summary = batch.run_batch(BatchClient(), self.output, self.cache)
        self.assertEqual((summary["teams"], summary["players"]), (1, 1))
        for kind in ("teams", "players"):
            self.assertEqual(len(sync.load_records(self.output / (kind + "_prepared.json"), kind)), 1)
        self.assertEqual(summary["productionImports"], 0)

    def test_resume_reuses_complete_pages_without_new_queries(self):
        batch.run_batch(BatchClient(), self.output, self.cache)
        client = BatchClient()
        batch.run_batch(client, self.output, self.cache)
        self.assertEqual(client.queries, [])

    def test_refresh_rechecks_pages_and_quarantines_changed_identity(self):
        batch.run_batch(BatchClient(), self.output, self.cache)
        client = BatchClient()
        client.entities["Q301"]["labels"]["en"]["value"] = "Changed Fictional Player"
        result = batch.run_batch(client, self.output, self.cache, refresh=True)
        self.assertTrue(client.queries)
        self.assertTrue(result["reviewRequired"])
        self.assertEqual(result["players"], 0)
        self.assertEqual(json.loads((self.output / "players_prepared.json").read_text())["players"], [])

    def test_rate_limit_retains_validated_prior_team_and_does_not_ack_player_page(self):
        client = BatchClient()
        original = client.query
        def limited(query):
            if "p:P54" in query:
                raise CatalogStopped("fictional HTTP 429; no retry")
            return original(query)
        client.query = limited
        result = batch.run_batch(client, self.output, self.cache)
        self.assertEqual(result["teams"], 1)
        self.assertEqual(result["players"], 0)
        self.assertIn("429", result["stopReason"])
        resumed = batch.run_batch(BatchClient(), self.output, self.cache)
        self.assertEqual(resumed["players"], 1)

    def test_api_only_candidates_skip_missing_english_labels_and_resume(self):
        client = BatchClient()
        client.entities["Q999"] = {"id": "Q999", "labels": {}, "claims": {}}
        def search(name):
            if name == "La Liga":
                return [{"wikidataId": "Q100"}]
            return [{"wikidataId": "Q999"}, {"wikidataId": "Q201"}]
        client.search_competition = search
        path = Path(self.directory.name) / "candidates.json"
        path.write_text(json.dumps({"candidates": [{"kind": "teams", "name": "Fictional FC", "scope": "laLiga"}]}))
        result = batch.run_candidates(client, path, self.output, self.cache)
        self.assertEqual(result["teams"], 1)
        client.search_competition = lambda name: self.fail("Completed candidate should not be searched again")
        self.assertEqual(batch.run_candidates(client, path, self.output, self.cache)["teams"], 1)

    def test_candidate_historic_membership_survives_preferred_other_team(self):
        client = BatchClient()
        client.entities["Q301"]["claims"]["P54"].append(dict(claim({"id": "Q999"}), rank="preferred"))
        path = Path(self.directory.name) / "names.json"
        path.write_text(json.dumps({"candidates": [
            {"kind": "teams", "name": "Fictional FC", "scope": "laLiga"},
            {"kind": "players", "name": "Fictional Player", "scope": "laLiga"}]}))
        client.search_competition = lambda name: [{"wikidataId": {"La Liga": "Q100", "Fictional FC": "Q201", "Fictional Player": "Q301"}[name]}]
        result = batch.run_candidates(client, path, self.output, self.cache)
        self.assertEqual((result["teams"], result["players"]), (1, 1))
        self.assertEqual(result["relationshipsVerified"], 0)  # No selected interval supplied.

    def test_title_lookup_missing_match_searches_only_unresolved_name(self):
        client = BatchClient()
        client.get_entities_by_titles = Mock(return_value={})
        path = Path(self.directory.name) / "names.json"
        path.write_text(json.dumps({"candidates": [{"kind": "teams", "name": "Unresolved FC", "scope": "laLiga"}]}))
        client.search_competition = Mock(return_value=[])
        result = batch.run_candidates(client, path, self.output, self.cache, title_batch=True)
        client.search_competition.assert_called_once_with("Unresolved FC")
        self.assertEqual(result["teams"], 0)
        self.assertEqual(result["reviewRequired"], 1)

    def test_bad_candidates_fail_before_output_or_network(self):
        path = Path(self.directory.name) / "bad.json"
        path.write_text(json.dumps({"candidates": [{"kind": [], "name": "Wrong", "scope": "laLiga"}]}))
        client = Mock()
        with self.assertRaises(ValidationError):
            batch.run_candidates(client, path, self.output, self.cache, title_batch=True)
        client.get_entities_by_titles.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_optional_unknown_prefetch_claim_does_not_skip_required_validation(self):
        client = BatchClient()
        client.entities["Q301"]["claims"]["P641"] = [{"rank": "normal", "mainsnak": {"snaktype": "somevalue"}}]
        batch.prefetch(client, ["Q301"])
        client.entities["Q301"]["claims"].pop("P413")
        result = batch.run_batch(client, self.output, self.cache)
        self.assertEqual(result["players"], 0)
        self.assertEqual(result["reviewRequired"], 1)

    def test_application_abbreviation_is_preserved_instead_of_full_label(self):
        client = BatchClient()
        with patch.object(batch, "application_short_names", return_value={"Q201": "FCT"}):
            batch.run_batch(client, self.output, self.cache)
        row = sync.load_records(self.output / "teams_prepared.json", "teams")[0]
        self.assertEqual(row["shortName"], "FCT")
        self.assertEqual(row["name"], "Fictional FC")

    def test_windows_ascii_console_cannot_abort_multilingual_discovery(self):
        buffer = io.BytesIO()
        writer = io.TextIOWrapper(buffer, encoding="ascii")
        def fake_run(*args, **kwargs):
            print("Fictional \u0130 Name")
            return {"stopReason": None}
        with patch.object(batch, "CatalogClient"), patch.object(batch, "run_candidates", side_effect=fake_run), redirect_stdout(writer):
            self.assertEqual(batch.main(["--discover", "--candidates", "fictional.json"]), 0)
        writer.flush()
        self.assertIn("Fictional \u0130 Name", buffer.getvalue().decode("utf-8"))
        writer.close()

    def test_national_name_normalization_does_not_accept_womens_team(self):
        self.assertEqual(batch.national_name("Example men's national association football team"),
                         batch.national_name("Example national football team"))
        self.assertNotEqual(batch.national_name("Example women's national football team"),
                            batch.national_name("Example national football team"))

    def test_scoped_search_still_rejects_nonfootball_league_and_accepts_unique_country(self):
        client = BatchClient()
        client.entities["Q999"] = entity("Q999", "La Liga", {"P31": [claim({"id": "Q998"})]})
        client.entities["Q998"] = entity("Q998", "ice hockey league")
        def search(name):
            if name == "Fictional FC": return [{"wikidataId": "Q201"}]
            return [{"wikidataId": "Q100" if "Spain" in name else "Q999"}]
        client.search_competition = search
        path = Path(self.directory.name) / "names.json"
        path.write_text(json.dumps({"candidates": [{"kind": "teams", "name": "Fictional FC", "scope": "laLiga"}]}))
        result = batch.run_candidates(client, path, self.output, self.cache)
        self.assertEqual(result["teams"], 1)
        state = batch.load_state(self.output / "catalog_checkpoint.json")
        self.assertEqual(state["references"]["laLiga"]["competitionWikidataId"], "Q100")


if __name__ == "__main__":
    unittest.main()

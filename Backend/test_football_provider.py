"""Fictional, offline transports: importing/running tests never contacts a service."""

import copy
import io
import json
import unittest
from datetime import date, datetime, timedelta, timezone
from urllib.error import HTTPError, URLError

from football_provider import ApiFootballClient, ProviderError, QuotaBudget, QuotaExceeded, validate_envelope
from football_scope import SCOPE, ScopeError, inspect_competition, scope_entry


NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
SECRET = "fictional-secret-not-a-real-api-key"


def envelope(records=None, page=1, total=1):
    records = [] if records is None else records
    return {"errors": [], "results": len(records), "response": records,
            "paging": {"current": page, "total": total}}


class Response:
    def __init__(self, value=None, headers=None, status=200, raw=None):
        self.content = raw if raw is not None else json.dumps(envelope() if value is None else value).encode()
        self.headers, self.status = headers or {}, status

    def read(self, size):
        return self.content[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Opener:
    def __init__(self, response):
        self.response, self.calls = response, []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def client(response=None, daily=100, minute=10):
    opener = Opener(Response() if response is None else response)
    budget = QuotaBudget(daily, minute, clock=lambda: NOW)
    return ApiFootballClient(SECRET, budget, opener=opener), opener


class ProviderTests(unittest.TestCase):
    def test_exact_host_endpoint_and_one_request(self):
        api, opener = client(Response(envelope([{"fictional": True}])))
        self.assertEqual(api.get("/leagues", {"id": 140})["results"], 1)
        request, timeout = opener.calls[0]
        self.assertEqual(request.full_url, "https://v3.football.api-sports.io/leagues?id=140")
        self.assertNotIn(SECRET, request.full_url)
        self.assertEqual(request.get_header("X-apisports-key"), SECRET)
        self.assertEqual(timeout, 20)
        self.assertEqual(api.requests_used, 1)

    def test_invalid_requests_use_no_quota_or_transport(self):
        api, opener = client()
        for endpoint, params in [("https://evil.invalid", {}), ("/account", {}), ([], {}),
                                 ("/teams", {"api_key": SECRET}), ("/teams", {"id": True}),
                                 ("/teams", {"page": "1"}), ("/teams", {"search": "a\nb"})]:
            with self.assertRaises(ProviderError):
                api.get(endpoint, params)
        self.assertEqual(api.requests_used, 0)
        self.assertEqual(opener.calls, [])

    def test_page_metadata_is_preserved_and_no_auto_pagination(self):
        api, opener = client(Response(envelope([{"fictional": True}], page=2, total=4)))
        self.assertEqual(api.get("/players", {"league": 140, "season": 2026, "page": 2})["paging"]["total"], 4)
        self.assertEqual(len(opener.calls), 1)
        with self.assertRaises(ProviderError):
            validate_envelope(envelope(page=2, total=4), expected_page=1)

    def test_network_failure_counts_attempt_and_has_no_raw_details_or_retry(self):
        api, opener = client(URLError(SECRET))
        with self.assertRaises(ProviderError) as error:
            api.get("/leagues", {"id": 140})
        self.assertNotIn(SECRET, str(error.exception))
        self.assertEqual(api.requests_used, 1)
        self.assertEqual(api.budget.daily_used, 1)
        self.assertEqual(len(opener.calls), 1)

    def test_http_errors_hide_bodies_and_do_not_retry(self):
        for status in (301, 401, 403, 429, 500):
            failure = HTTPError("https://fictional.invalid", status, SECRET, {}, io.BytesIO(SECRET.encode()))
            api, opener = client(failure)
            with self.assertRaises(ProviderError) as error:
                api.get("/leagues", {"id": 140})
            self.assertEqual(error.exception.status, status)
            self.assertNotIn(SECRET, str(error.exception))
            self.assertEqual(api.last_http_status, status)
            self.assertEqual(len(opener.calls), 1)
            if status == 429:
                with self.assertRaises(QuotaExceeded):
                    api.get("/leagues", {"id": 140})
                self.assertEqual(len(opener.calls), 1)

    def test_dictionary_and_list_errors_are_safe(self):
        for errors in ({"plan": SECRET}, ["subscription " + SECRET], {"limit": SECRET}, ["quota " + SECRET]):
            value = envelope(); value["errors"] = errors
            api, _ = client(Response(value))
            with self.assertRaises(ProviderError) as error:
                api.get("/leagues", {"id": 140})
            self.assertNotIn(SECRET, str(error.exception))

    def test_invalid_json_and_duplicate_fields_are_rejected(self):
        for body in (b"not json", b'{"errors":[],"errors":[],"response":[],"results":0,"paging":{"current":1,"total":1}}'):
            api, _ = client(Response(raw=body))
            with self.assertRaises(ProviderError):
                api.get("/leagues", {"id": 140})

    def test_bad_envelopes_and_empty_results(self):
        self.assertEqual(validate_envelope(envelope())["response"], [])
        for change in ({"errors": None}, {"response": {}}, {"results": True}, {"results": 1},
                       {"paging": {}}, {"paging": {"current": 2, "total": 1}}):
            value = envelope(); value.update(change)
            with self.assertRaises(ProviderError):
                validate_envelope(value)

    def test_response_size_bound(self):
        from unittest.mock import patch
        api, _ = client(Response(raw=b"x" * 101))
        with patch("football_provider.MAX_RESPONSE_BYTES", 100), self.assertRaises(ProviderError):
            api.get("/leagues", {"id": 140})

    def test_zero_provider_remaining_still_allows_current_response(self):
        api, opener = client(Response(headers={"X-RateLimit-Requests-Remaining": "0"}))
        self.assertEqual(api.get("/leagues", {"id": 140})["response"], [])
        with self.assertRaises(QuotaExceeded):
            api.get("/leagues", {"id": 140})
        self.assertEqual(len(opener.calls), 1)

    def test_quota_reservation_saved_before_http_and_hook_failures_are_closed(self):
        api, opener = client()
        ledger = []
        def reserve_ledger():
            self.assertEqual(len(opener.calls), 0)
            self.assertEqual(api.requests_used, 1)
            ledger.append(api.budget.snapshot())
        api.before_request = reserve_ledger
        api.get("/leagues", {"id": 140})
        self.assertEqual(ledger[0]["dailyUsed"], 1)
        self.assertEqual(len(opener.calls), 1)
        api, opener = client()
        def fail():
            raise OSError(SECRET)
        api.before_request = fail
        with self.assertRaises(ProviderError) as error:
            api.get("/leagues", {"id": 140})
        self.assertNotIn(SECRET, str(error.exception))
        self.assertEqual(api.requests_used, 1)
        self.assertEqual(api.budget.daily_used, 1)
        self.assertEqual(len(opener.calls), 0)


class QuotaTests(unittest.TestCase):
    def test_daily_budget_counts_failed_and_successful_attempts(self):
        budget = QuotaBudget(2, 10, clock=lambda: NOW)
        budget.reserve(); budget.reserve()
        with self.assertRaises(QuotaExceeded):
            budget.reserve()
        self.assertEqual(budget.remaining["daily"], 0)

    def test_rolling_minute_and_local_midnight(self):
        clock = [NOW]
        budget = QuotaBudget(2, 1, clock=lambda: clock[0])
        budget.reserve()
        clock[0] += timedelta(seconds=59)
        with self.assertRaises(QuotaExceeded):
            budget.reserve()
        clock[0] += timedelta(seconds=1)
        budget.reserve()
        clock[0] += timedelta(days=1)
        budget.reserve()
        self.assertEqual(budget.daily_used, 1)
        self.assertEqual(budget.requests_used, 3)

    def test_provider_headers_cannot_raise_configured_budget(self):
        budget = QuotaBudget(10, 2, clock=lambda: NOW)
        budget.observe({"x-ratelimit-requests-remaining": "99999", "x-ratelimit-remaining": "99999"})
        self.assertEqual(budget.remaining["daily"], 10)
        budget.observe({"x-ratelimit-requests-remaining": "1"})
        budget.reserve()
        with self.assertRaises(QuotaExceeded):
            budget.reserve()

    def test_provider_exhaustion_not_reset_by_guessing_daily_boundary(self):
        clock = [NOW]
        budget = QuotaBudget(100, 10, clock=lambda: clock[0])
        budget.observe({"x-ratelimit-requests-remaining": "0"})
        clock[0] += timedelta(days=1)
        with self.assertRaises(QuotaExceeded):
            budget.reserve()

    def test_bad_budgets_and_backward_clock(self):
        for values in ((0, 1), (10, -1), (True, 1)):
            with self.assertRaises(ProviderError):
                QuotaBudget(*values)
        budget = QuotaBudget(clock=lambda: NOW)
        budget.reserve()
        with self.assertRaises(QuotaExceeded):
            budget.reserve(NOW - timedelta(seconds=1))

    def test_quota_only_ledger_restores_across_worker_restart(self):
        budget = QuotaBudget(2, 10, clock=lambda: NOW)
        budget.reserve()
        saved = budget.snapshot()
        self.assertNotIn(SECRET, json.dumps(saved))
        other = QuotaBudget(2, 10, clock=lambda: NOW).restore(saved)
        other.reserve()
        with self.assertRaises(QuotaExceeded):
            other.reserve()
        for change in ({"dailyUsed": -1}, {"dailyLimit": 100}, {"blocked": "false"}, {"version": True}):
            invalid = copy.deepcopy(saved); invalid.update(change)
            with self.assertRaises(ProviderError):
                QuotaBudget(2, 10, clock=lambda: NOW).restore(invalid)


class ScopeTests(unittest.TestCase):
    def record(self, provider_id=140):
        expected = scope_entry(provider_id)
        return {"league": {"id": provider_id, "name": expected["name"], "type": expected["type"]},
                "country": {"name": expected["country"]}, "seasons": [{"year": expected["seasons"][0],
                    "start": "2026-08-01", "end": "2027-05-01", "coverage": {"standings": True,
                        "fixtures": {"events": True, "lineups": False}}}]}

    def evidence(self, provider_id=140):
        return {"providerId": provider_id, "gender": "men", "level": "senior",
                "teamKind": scope_entry(provider_id)["teamKind"], "evidence": "Fictional independent review for offline test only"}

    def test_only_six_initial_competitions_and_requested_seasons(self):
        self.assertEqual(set(SCOPE), {1, 39, 61, 78, 135, 140})
        for excluded in (143, 667, 556, 2, 3, 40, True, "140"):
            with self.assertRaises(ScopeError):
                scope_entry(excluded)
        with self.assertRaises(ScopeError):
            scope_entry(140, 2025)
        with self.assertRaises(ScopeError):
            scope_entry(140, True)

    def test_world_cup_is_national_and_historical_only(self):
        self.assertEqual(scope_entry(1, 2022)["teamKind"], "national")
        self.assertEqual(scope_entry(1, 2026)["teamKind"], "national")
        with self.assertRaises(ScopeError):
            scope_entry(1, 2026, live=True)
        self.assertEqual(scope_entry(39, 2026, live=True)["teamKind"], "club")

    def test_name_identity_does_not_prove_mens_classification(self):
        result = inspect_competition(self.record(), 140, today=date(2028, 1, 1))
        self.assertEqual(result["identityStatus"], "VERIFIED")
        self.assertEqual(result["scopeStatus"], "REVIEW REQUIRED")
        self.assertFalse(result["mappingSaved"])
        result = inspect_competition(self.record(), 140, self.evidence(), today=date(2028, 1, 1))
        self.assertEqual(result["scopeStatus"], "VERIFIED")
        self.assertEqual(result["seasons"][0]["seasonAccess"], "UNKNOWN")

    def test_wrong_womens_youth_country_or_type_never_auto_accepted(self):
        for field, value in (("name", "La Liga Women"), ("name", "La Liga U21"), ("id", 143), ("type", "Cup")):
            record = self.record(); record["league"][field] = value
            self.assertEqual(inspect_competition(record, 140, self.evidence())["identityStatus"], "REVIEW REQUIRED")
        record = self.record(); record["country"]["name"] = "Italy"
        self.assertEqual(inspect_competition(record, 140, self.evidence())["identityStatus"], "REVIEW REQUIRED")

    def test_season_token_not_calendar_year_and_missing_coverage_not_invented(self):
        record = self.record(); season = record["seasons"][0]
        season["start"], season["end"] = "2027-01-01", "2027-02-01"
        result = inspect_competition(record, 140, self.evidence(), today=date(2028, 1, 1))
        self.assertEqual(result["seasons"][0]["issues"], [])
        self.assertIsNone(result["seasons"][0]["coverage"]["players"])
        self.assertFalse(result["seasons"][0]["coverage"]["fixtures"]["lineups"])

    def test_future_missing_duplicate_and_bad_season_dates_require_review(self):
        for seasons in (None, [], [self.record()["seasons"][0]] * 2,
                        [{"year": 2026, "start": "invalid", "end": None}],
                        [{"year": 2026, "start": "2027-01-01", "end": "2026-01-01"}]):
            record = self.record(); record["seasons"] = seasons
            self.assertTrue(inspect_competition(record, 140)["seasons"][0]["issues"])
        self.assertTrue(inspect_competition(self.record(), 140, today=date(2026, 1, 1))["seasons"][0]["issues"])

    def test_untrusted_display_fields_are_not_echoed(self):
        record = self.record(); record["league"]["name"] = SECRET
        result = inspect_competition(record, 140, api_key=SECRET)
        self.assertIsNone(result["identity"]["name"])
        self.assertNotIn(SECRET, json.dumps(result))


class ScopePreviewTests(unittest.TestCase):
    def test_default_preview_has_no_credentials_or_requests(self):
        from contextlib import redirect_stdout
        from unittest.mock import patch
        import preview_football_scope
        output = io.StringIO()
        with patch.object(preview_football_scope, "read_api_key", side_effect=AssertionError("No credential reads")), redirect_stdout(output):
            self.assertEqual(preview_football_scope.main([]), 0)
        self.assertIn("API requests attempted: 0", output.getvalue())

    def test_explicit_preview_exact_six_calls_and_no_persistence(self):
        from contextlib import redirect_stdout
        from unittest.mock import patch
        import preview_football_scope
        calls = []
        class FakeClient:
            def __init__(self, *args):
                self.requests_used = 0
                self.last_http_status = None
            def get(self, endpoint, params):
                calls.append((endpoint, params))
                self.requests_used += 1
                self.last_http_status = 200
                return envelope([ScopeTests().record(params["id"])])
        output = io.StringIO()
        with patch.object(preview_football_scope, "read_api_key", return_value=SECRET), patch.object(preview_football_scope, "ApiFootballClient", FakeClient), redirect_stdout(output):
            self.assertEqual(preview_football_scope.main(["--verify-competitions", "--max-requests", "6"]), 1)
        self.assertEqual(calls, [("/leagues", {"id": provider_id}) for provider_id in SCOPE])
        self.assertIn("API requests attempted: 6/6", output.getvalue())
        self.assertNotIn(SECRET, output.getvalue())
        self.assertIn("REVIEW REQUIRED", output.getvalue())


if __name__ == "__main__":
    unittest.main()

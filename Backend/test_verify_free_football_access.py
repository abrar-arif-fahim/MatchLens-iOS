"""Synthetic Free-plan verification tests. Never read credentials or call APIs."""

import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from football_provider import ProviderError, QuotaBudget, free_subscription_summary
from verify_free_football_access import main, verify_access


def envelope(rows):
    return {"errors": [], "results": len(rows), "response": rows, "paging": {"current": 1, "total": 1}}


class Client:
    def __init__(self, fail_at=None, rows=True):
        self.budget = QuotaBudget(daily_limit=60, per_minute_limit=10)
        self.requests_used, self.last_http_status = 0, None
        self.calls, self.fail_at, self.rows = [], fail_at, rows

    def get(self, endpoint, params):
        self.budget.reserve()
        self.requests_used += 1
        self.last_http_status = 200
        self.calls.append((endpoint, copy.deepcopy(params)))
        if self.requests_used == self.fail_at:
            raise ProviderError("Provider subscription/season access restriction; no fallback request was made.")
        if endpoint == "/status":
            return {"plan": "Free", "active": True, "requestsUsed": 6, "dailyLimit": 100}
        if endpoint == "/leagues":
            return envelope([{"league": {"id": 140, "name": "La Liga", "type": "League"}, "country": {"name": "Spain"}, "seasons": []}])
        if endpoint == "/fixtures" and "season" in params and self.rows:
            return envelope([{"fixture": {"id": 900001}, "league": {"id": 140, "season": params["season"]}}])
        return envelope([])


class FreeAccessTests(unittest.TestCase):
    def test_account_identity_and_private_details_are_not_returned(self):
        value = free_subscription_summary({"errors": [], "response": {
            "account": {"email": "fictional@example.invalid", "secret": "SENSITIVE_MARKER"},
            "subscription": {"plan": "Free", "active": True}, "requests": {"current": 3, "limit_day": 100}}})
        self.assertEqual(value, {"plan": "Free", "active": True, "requestsUsed": 3, "dailyLimit": 100})

    def test_paid_inactive_and_incomplete_subscriptions_fail_closed(self):
        for subscription in [{"plan": "Pro", "active": True}, {"plan": "Free", "active": False}, {}]:
            with self.assertRaises(ProviderError):
                free_subscription_summary({"errors": {}, "response": {"subscription": subscription, "requests": {"current": 0, "limit_day": 100}}})

    def test_default_command_reads_no_key_and_makes_no_request(self):
        with patch("verify_free_football_access.read_api_key", side_effect=AssertionError("No credentials")), redirect_stdout(io.StringIO()):
            self.assertEqual(main([]), 0)

    def test_current_season_restriction_stops_all_remaining_requests(self):
        client = Client(fail_at=3)
        result = verify_access(client)
        self.assertEqual(result["requests"], 3)
        self.assertEqual(result["checks"][-1]["status"], "BLOCKED")
        self.assertEqual(client.calls[-1][1]["season"], 2026)
        self.assertFalse(any(path in {"/players", "/teams"} for path, _ in client.calls))

    def test_exact_ten_maximum_and_explicit_fixture_id_for_details(self):
        client = Client()
        result = verify_access(client)
        self.assertEqual(result["requests"], 10)
        self.assertEqual(client.calls[-3:], [("/fixtures/events", {"fixture": 900001}),
                                            ("/fixtures/statistics", {"fixture": 900001}),
                                            ("/fixtures/lineups", {"fixture": 900001})])

    def test_empty_fixture_result_never_invents_id_or_calls_details(self):
        client = Client(rows=False)
        result = verify_access(client)
        self.assertEqual(result["requests"], 7)
        self.assertTrue(all(row["status"] == "NOT TESTED" for row in result["checks"][-3:]))

    def test_invalid_budget_season_and_small_budget(self):
        for season, limit in [(True, 10), (2026, 11), (2027, 10), (2026, 0)]:
            with self.assertRaises(ProviderError):
                verify_access(Client(), season=season, max_requests=limit)
        self.assertEqual(verify_access(Client(), max_requests=1)["requests"], 1)

    def test_other_clients_usage_preserves_manual_headroom(self):
        budget = QuotaBudget(daily_limit=60)
        budget.reserve()
        budget.observe({"x-ratelimit-requests-limit": "100", "x-ratelimit-requests-remaining": "50"})
        self.assertEqual(budget.remaining["daily"], 10)
        budget.observe({"X-Ratelimit-Requests-Limit": "100", "X-Ratelimit-Requests-Remaining": "39"})
        self.assertEqual(budget.remaining["daily"], 0)
        with self.assertRaises(ProviderError):
            budget.reserve()

    def test_explicit_access_review_preserves_spent_quota_and_limits(self):
        from football_quota_ledger import LocalQuotaLedger
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quota.json"
            ledger = LocalQuotaLedger(path); ledger.initialize()
            with ledger.exclusive() as transaction:
                quota = QuotaBudget(60, 5)
                quota.reserve(); quota.reserve()
                quota.blocked = True
                before = quota.snapshot()
                transaction.save(before)
                transaction.save_metadata(haltReason="accessRestriction")
            def inspect(client, **options):
                self.assertFalse(client.budget.blocked)
                after = client.budget.snapshot()
                # The monotonic clock checkpoint advances when restored; every
                # reservation and provider limit must still remain unchanged.
                ignored = {"blocked", "lastNow"}
                self.assertEqual({k:v for k,v in before.items() if k not in ignored},
                                 {k:v for k,v in after.items() if k not in ignored})
                client.budget.reserve()
                return {"checks": [], "requests": 1, "storedRecords": 0}
            with patch("verify_free_football_access.read_api_key", return_value="fictional-test-key"), patch("verify_free_football_access.ApiFootballClient", side_effect=lambda key,budget,**kw: SimpleNamespace(budget=budget)), patch("verify_free_football_access.verify_access", side_effect=inspect), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--verify", "--review-restriction", "--ledger", str(path), "--max-requests", "1"]), 0)
            with ledger.exclusive() as transaction:
                self.assertEqual(transaction.load()["requestsUsed"], before["requestsUsed"] + 1)

    def test_review_flag_cannot_clear_a_manual_halt(self):
        from football_quota_ledger import LocalQuotaLedger
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quota.json"
            ledger = LocalQuotaLedger(path); ledger.initialize()
            with ledger.exclusive() as transaction:
                transaction.save_metadata(haltReason="manualReview")
            with patch("verify_free_football_access.read_api_key", return_value="fictional-test-key"), patch("verify_free_football_access.ApiFootballClient", side_effect=AssertionError("No request")), redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--verify", "--review-restriction", "--ledger", str(path)]), 1)


if __name__ == "__main__":
    unittest.main()

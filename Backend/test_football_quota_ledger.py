"""Offline quota and free-job safety tests. All transports and fixtures are fake."""

import base64
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from football_provider import ApiFootballClient, ProviderError, QuotaBudget, QuotaExceeded
from football_quota_ledger import (GitHubQuotaLedger, LedgerError, LocalQuotaLedger,
                                   initial_state, validate_state)
from run_free_football_sync import main, run_once, zero_cost_guard
from test_football_feed import Client, FeedFixtures, envelope, fixture, review
from football_feed import FootballDataService


NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "quota.json"
        self.now = NOW
        self.ledger = LocalQuotaLedger(self.path, clock=lambda: self.now)

    def test_missing_ledger_does_not_silently_refund_quota(self):
        with self.assertRaises(LedgerError), self.ledger.exclusive():
            pass
        self.assertFalse(self.path.exists())

    def test_known_earlier_ledger_schema_retains_spent_quota_and_halt(self):
        state = initial_state(clock=lambda: self.now)
        budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(state["quota"])
        budget.reserve(); state["quota"] = budget.snapshot()
        state["haltReason"] = "accessRestriction"
        for field in ("trackedProviderIds", "reconcileNext", "reconcileCursor"):
            state.pop(field)
        self.path.write_text(json.dumps(state), encoding="utf-8")
        with self.ledger.exclusive() as transaction:
            restored = transaction.load()
            self.assertEqual(restored["dailyUsed"], 1)
            self.assertTrue(restored["blocked"])
            self.assertEqual(transaction.metadata()["trackedProviderIds"], [])
            with self.assertRaises(QuotaExceeded):
                QuotaBudget(60, 5, clock=lambda: self.now).restore(restored).reserve()

    def test_halt_metadata_blocks_consumers_even_before_utc_day_reset(self):
        self.ledger.initialize()
        with self.ledger.exclusive() as transaction:
            transaction.save_metadata(haltReason="accessRestriction")
        with self.ledger.exclusive() as transaction:
            self.assertTrue(transaction.load()["blocked"])

    def test_explicit_initialization_cannot_overwrite_spent_quota(self):
        self.ledger.initialize()
        with self.assertRaises(LedgerError):
            self.ledger.initialize()
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            budget.reserve(); transaction.save(budget.snapshot())
        restarted = LocalQuotaLedger(self.path, clock=lambda: self.now)
        with restarted.exclusive() as transaction:
            self.assertEqual(transaction.load()["dailyUsed"], 1)

    def test_corruption_and_concurrent_process_lock_fail_closed(self):
        self.ledger.initialize()
        with self.ledger.exclusive():
            with self.assertRaises(LedgerError), self.ledger.exclusive():
                pass
        self.path.write_text('{"not":"quota"}', encoding="utf-8")
        with self.assertRaises(ProviderError), self.ledger.exclusive():
            pass

    def test_atomic_save_failure_retains_previous_reservation(self):
        self.ledger.initialize()
        before = self.path.read_bytes()
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            budget.reserve()
            with patch("football_quota_ledger.os.replace", side_effect=OSError("fictional disk failure")):
                with self.assertRaises(LedgerError):
                    transaction.save(budget.snapshot())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob("quota-*.tmp")), [])

    def test_reservation_is_persisted_before_http_and_failed_http_still_counts(self):
        self.ledger.initialize()
        class FakeTransport:
            calls = 0
            def open(inner, request, timeout):
                inner.calls += 1
                self.assertEqual(json.loads(self.path.read_text())["quota"]["dailyUsed"], 1)
                raise OSError("fictional outage")
        transport = FakeTransport()
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            client = ApiFootballClient("fictional-key", budget, opener=transport,
                                       before_request=lambda: transaction.save(budget.snapshot()))
            with self.assertRaises(ProviderError):
                client.get("/fixtures", {"live": "140"})
            transaction.save(budget.snapshot())
        self.assertEqual(transport.calls, 1)
        self.assertEqual(json.loads(self.path.read_text())["quota"]["dailyUsed"], 1)

    def test_sixty_daily_calls_is_hard_limit_across_restarts(self):
        self.ledger.initialize()
        for _ in range(60):
            with self.ledger.exclusive() as transaction:
                budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
                budget.reserve(); transaction.save(budget.snapshot())
            self.now += timedelta(minutes=1)
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            with self.assertRaises(QuotaExceeded):
                budget.reserve()
        with self.assertRaises(LedgerError):
            LocalQuotaLedger(self.path, daily_limit=61)

    def test_direct_utc_daily_reset_preserves_cumulative_usage(self):
        self.ledger.initialize()
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            budget.reserve(); budget.observe({"x-ratelimit-requests-remaining": "0"})
            transaction.save(budget.snapshot())
        self.now += timedelta(days=1)
        with self.ledger.exclusive() as transaction:
            state = transaction.load()
            self.assertEqual(state["dailyUsed"], 0)
            self.assertEqual(state["requestsUsed"], 1)
            self.assertIsNone(state["providerDailyRemaining"])

    def test_access_halt_is_not_automatically_cleared_at_midnight(self):
        self.ledger.initialize()
        with self.ledger.exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: self.now).restore(transaction.load())
            budget.blocked = True; transaction.save(budget.snapshot())
            transaction.save_metadata(haltReason="accessRestriction")
        self.now += timedelta(days=1)
        with self.ledger.exclusive() as transaction:
            self.assertTrue(transaction.load()["blocked"])
            self.assertEqual(transaction.metadata()["haltReason"], "accessRestriction")

    def test_ledger_rejects_scores_credentials_and_arbitrary_metadata(self):
        state = initial_state(clock=lambda: NOW)
        for extra in ({"apiKey": "fictional-key"}, {"scores": [1, 0]}, {"response": []}):
            with self.assertRaises(LedgerError):
                validate_state({**state, **extra}, clock=lambda: NOW)
        self.ledger.initialize()
        with self.ledger.exclusive() as transaction:
            with self.assertRaises(LedgerError):
                transaction.save_metadata(scores=[1, 0])


class FakeGitHub:
    def __init__(self):
        self.state, self.sha, self.puts = initial_state(clock=lambda: NOW), "a" * 40, 0
        self.fail_put = None

    def open(self, request, timeout):
        if request.method == "GET":
            payload = {"type": "file", "encoding": "base64", "sha": self.sha,
                       "content": base64.b64encode(json.dumps(self.state).encode()).decode()}
        else:
            data = json.loads(request.data)
            self.puts += 1
            if self.fail_put == self.puts or data["sha"] != self.sha:
                raise HTTPError(request.full_url, 409, "fictional CAS conflict", {}, io.BytesIO())
            self.state = json.loads(base64.b64decode(data["content"]))
            self.sha = format(self.puts, "040x")
            payload = {"content": {"sha": self.sha}}
        response = io.BytesIO(json.dumps(payload).encode())
        response.status = 200
        return response


class GitHubLedgerTests(unittest.TestCase):
    def ledger(self, transport):
        return GitHubQuotaLedger("fictional/repository", "fictional-token", opener=transport, clock=lambda: NOW)

    def test_every_request_reservation_uses_sha_compare_and_swap(self):
        github = FakeGitHub()
        with self.ledger(github).exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: NOW).restore(transaction.load())
            budget.reserve(); transaction.save(budget.snapshot())
            self.assertEqual(github.state["quota"]["dailyUsed"], 1)
            self.assertIsNotNone(github.state["lease"])
        self.assertIsNone(github.state["lease"])
        self.assertEqual(github.puts, 3)  # Acquire, durable reserve, release.

    def test_other_worker_cannot_overlap_active_lease(self):
        github = FakeGitHub()
        with self.ledger(github).exclusive():
            with self.assertRaises(LedgerError), self.ledger(github).exclusive():
                pass

    def test_failed_reservation_never_reaches_provider(self):
        github = FakeGitHub()
        github.fail_put = 2
        with self.ledger(github).exclusive() as transaction:
            budget = QuotaBudget(60, 5, clock=lambda: NOW).restore(transaction.load())
            opener = unittest.mock.Mock()
            client = ApiFootballClient("fictional-key", budget, opener=opener,
                                       before_request=lambda: transaction.save(budget.snapshot()))
            with self.assertRaises(ProviderError):
                client.get("/fixtures", {"live": "140"})
            opener.open.assert_not_called()

    def test_missing_branch_state_never_creates_a_fresh_budget(self):
        github = FakeGitHub()
        github.state = {"invalid": True}
        with self.assertRaises(ProviderError), self.ledger(github).exclusive():
            pass
        self.assertEqual(github.puts, 0)


class FreeRunnerTests(FeedFixtures, unittest.TestCase):
    def environment(self):
        return {"MATCHLENS_SYNC_ENABLED": "true", "MATCHLENS_ZERO_COST_VERIFIED": "true",
                "MATCHLENS_REPOSITORY_PUBLIC": "true", "MATCHLENS_CONFIRM_RUN": "RUN_READ_ONLY",
                "GITHUB_EVENT_NAME": "workflow_dispatch"}

    def test_disabled_default_does_not_load_config_credentials_or_network(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("run_free_football_sync.load_config", side_effect=AssertionError("No config needed")):
            self.assertEqual(main([], environment={}), 0)
        self.assertIn("DISABLED", output.getvalue())

    def test_kill_switch_free_review_public_repo_and_explicit_approval_required(self):
        self.assertIsNone(zero_cost_guard(self.environment()))
        for key in self.environment():
            environment = self.environment(); environment.pop(key)
            self.assertIsNotNone(zero_cost_guard(environment))
        for visibility in ("false", "private", ""):
            environment = self.environment(); environment["MATCHLENS_REPOSITORY_PUBLIC"] = visibility
            self.assertIn("BLOCKED", zero_cost_guard(environment))

    def test_read_only_refresh_deduplicates_between_processes_without_storing_scores(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = LocalQuotaLedger(Path(directory) / "quota.json")
            ledger.initialize()
            results = []
            for _ in range(2):
                client = Client(envelope([fixture("1H")]))
                client.budget = QuotaBudget(60, 5)
                client.before_request = None
                client.requests_used = 0
                service = FootballDataService(client, self.mapping, self.teams, self.catalog,
                                              scope_reviews={140: review()}, team_kinds=self.kinds)
                results.append(run_once(service, ledger))
            self.assertEqual(results[0]["changedMatches"], 1)
            self.assertEqual(results[1]["changedMatches"], 0)
            state = json.loads(ledger.path.read_text())
            self.assertNotIn("homeScore", ledger.path.read_text())
            self.assertEqual(state["trackedProviderIds"], [900001])
            self.assertIsNone(state["lastSuccessfulSyncUtc"])

    def test_workflow_has_no_active_schedule_paid_runner_or_artifact_storage(self):
        source = (Path(__file__).parent.parent / ".github/workflows/football-sync.yml").read_text()
        lines = [line for line in source.splitlines() if not line.lstrip().startswith("#")]
        enabled = "\n".join(lines)
        self.assertIn("workflow_dispatch:", enabled)
        self.assertNotIn("schedule:", enabled)
        self.assertIn("runs-on: ubuntu-latest", enabled)
        self.assertIn("github.event.repository.private == false", enabled)
        self.assertIn("cancel-in-progress: false", enabled)
        self.assertIn("timeout-minutes: 5", enabled)
        for forbidden in ("upload-artifact", "actions/cache", "id-token: write", "gcloud ", "firebase deploy", "self-hosted", "windows-latest", "macos-latest"):
            self.assertNotIn(forbidden, enabled)


if __name__ == "__main__":
    unittest.main()

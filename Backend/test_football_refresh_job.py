"""Offline scheduler safety tests. No production transport, credentials or data."""

import copy
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

from football_feed import LiveMatchEngine
from football_provider import ApiFootballClient, QuotaBudget
from football_refresh_job import run_scheduled_refresh
from validate_match_schema import ValidationError


class FictionalLedger:
    # This pretends to be a durable ledger ONLY to exercise the adapter protocol.
    # It is not a suitable production implementation.
    durable = True

    def __init__(self):
        self.state = None
        self.locked = False
        self.saves = 0

    @contextmanager
    def exclusive(self):
        self.locked = True
        try:
            yield self
        finally:
            self.locked = False

    def load(self):
        return copy.deepcopy(self.state)

    def save(self, data):
        assert self.locked
        self.state = copy.deepcopy(data)
        self.saves += 1


class SchedulerSafetyTests(unittest.TestCase):
    def fixture(self):
        now = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
        ledger = FictionalLedger()
        client = ApiFootballClient("fictional-offline-key", QuotaBudget(clock=lambda: now), clock=lambda: now)

        class FakeService:
            def live_snapshot(self, tracked):
                client.budget.reserve()
                client.before_request()
                assert ledger.state["dailyUsed"] == 1  # Saved before simulated HTTP.
                return {"matches": [], "issues": [], "events": []}

        service = FakeService()
        service.client = client
        return LiveMatchEngine(service, clock=lambda: now), ledger

    def test_default_is_disabled_and_never_touches_dependencies(self):
        self.assertEqual(run_scheduled_refresh(None)["status"], "DISABLED")

    def test_enabled_requires_all_production_guards(self):
        engine, ledger = self.fixture()
        for kwargs in [{}, {"rights_evidence": "fictional approval"},
                       {"rights_evidence": "fictional approval", "ledger": ledger},
                       {"rights_evidence": "fictional approval", "ledger": SimpleNamespace(durable=False), "deliver": lambda r: None}]:
            with self.assertRaises(ValidationError):
                run_scheduled_refresh(engine, enabled=True, **kwargs)
        self.assertEqual(engine.service.client.requests_used, 0)

    def test_reservation_precedes_transport_and_empty_result_is_not_delivered(self):
        engine, ledger = self.fixture()
        deliveries = []
        result = run_scheduled_refresh(engine, enabled=True, rights_evidence="fictional reviewed rights",
                                       ledger=ledger, deliver=deliveries.append)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(ledger.state["dailyUsed"], 1)
        self.assertEqual(deliveries, [])
        self.assertIsNone(engine.service.client.before_request)
        self.assertFalse(ledger.locked)

    def test_wait_tick_does_not_spend_quota_again(self):
        engine, ledger = self.fixture()
        kwargs = dict(enabled=True, rights_evidence="fictional rights", ledger=ledger, deliver=lambda r: None)
        run_scheduled_refresh(engine, **kwargs)
        self.assertEqual(run_scheduled_refresh(engine, **kwargs)["status"], "WAIT")
        self.assertEqual(ledger.state["dailyUsed"], 1)

    def test_failed_delivery_restores_unsynchronized_engine_state(self):
        engine, ledger = self.fixture()
        def fake_snapshot(tracked):
            engine.service.client.budget.reserve()
            engine.service.client.before_request()
            # Minimal synthetic state used only by the fake service/engine test.
            return {"matches": [{"matchId": "demo_job", "sourceMatchId": "900001", "status": "live"}], "issues": []}
        engine.service.live_snapshot = fake_snapshot
        def failed_delivery(result):
            raise RuntimeError("fictional failure; never expose raw transport details")
        with self.assertRaisesRegex(ValidationError, "delivery failed"):
            run_scheduled_refresh(engine, enabled=True, rights_evidence="fictional rights", ledger=ledger, deliver=failed_delivery)
        self.assertEqual(ledger.state["dailyUsed"], 1)
        self.assertEqual(engine.matches, {})
        self.assertIsNone(engine.last_success)
        self.assertIsNone(engine.service.client.before_request)

    def test_failed_final_ledger_save_does_not_mark_data_as_synchronized(self):
        engine, ledger = self.fixture()
        original_save = ledger.save
        def fail_second_save(state):
            if ledger.saves == 1:
                raise OSError("fictional disk/network failure")
            original_save(state)
        ledger.save = fail_second_save
        deliveries = []
        with self.assertRaisesRegex(ValidationError, "ledger"):
            run_scheduled_refresh(engine, enabled=True, rights_evidence="fictional rights", ledger=ledger, deliver=deliveries.append)
        self.assertIsNone(engine.last_success)
        self.assertIsNone(engine.next_refresh)
        self.assertEqual(deliveries, [])
        self.assertEqual(ledger.state["dailyUsed"], 1)


if __name__ == "__main__":
    unittest.main()

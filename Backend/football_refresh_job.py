"""Disabled-by-default scheduler adapter. Importing it never starts a job.

The zero-cost Actions runner lives in run_free_football_sync.py. This reusable
adapter remains available for explicitly approved local integrations after the
owner supplies rights approval, a durable exclusive quota ledger and an approved
data-delivery callback. No cloud resource or billing activation is supported here.
"""

import copy

from football_feed import LiveMatchEngine
from validate_match_schema import ValidationError


def run_scheduled_refresh(engine, *, enabled=False, rights_evidence=None, ledger=None, deliver=None):
    """One tick, no polling loop. Does not deploy a job or implement a DB writer.

    Ledger interface: durable=True; exclusive() context manager returning a
    transaction with load()/save(quota_metadata). Persist reservation BEFORE HTTP
    through the client's before_request hook, including when a worker crashes.
    This is essential: saving counters only after an HTTP call is not safe.
    Delivery must be idempotent and receive only a successful changed snapshot.
    """
    if enabled is not True:
        return {"status": "DISABLED", "deployed": False, "writes": 0}
    if (not isinstance(rights_evidence, str) or not rights_evidence.strip()
            or ledger is None or getattr(ledger, "durable", False) is not True
            or not callable(getattr(ledger, "exclusive", None)) or not callable(deliver)):
        raise ValidationError("Activation requires reviewed rights, an exclusive durable quota ledger and approved delivery.")
    if not isinstance(engine, LiveMatchEngine):
        raise ValidationError("Supply the shared live engine.")
    client = engine.service.client
    # Do not silently run an uninstrumented transport: crashes must not refund
    # attempted calls or allow separate workers to each spend the same budget.
    if not hasattr(client, "before_request"):
        raise ValidationError("Client lacks the durable reservation hook; scheduled execution is blocked.")
    with ledger.exclusive() as transaction:
        saved = transaction.load()
        if saved is not None:
            client.budget.restore(saved)
        previous_hook = client.before_request
        previous_engine = {key: copy.deepcopy(value) for key, value in engine.__dict__.items() if key != "service" and key != "clock"}
        def reserve_durably():
            if previous_hook is not None:
                previous_hook()
            transaction.save(client.budget.snapshot())
        client.before_request = reserve_durably
        try:
            result = engine.tick()
        finally:
            client.before_request = previous_hook
            try:
                transaction.save(client.budget.snapshot())
            except Exception:
                engine.__dict__.update(previous_engine)
                raise ValidationError("Quota ledger could not be finalized; delivery cancelled and synchronization unconfirmed.") from None
        # Never publish partial, stale or failed conversions as a successful feed.
        if result["status"] == "OK" and (result["changes"] or result.get("eventChanges")):
            try:
                deliver(result)
            except Exception:
                # Do not mark an undelivered change as synchronized. A retried
                # delivery must still be idempotent if its previous outcome is unknown.
                engine.__dict__.update(previous_engine)
                raise ValidationError("Approved delivery failed; quota remains spent and synchronization is unconfirmed.") from None
        return result

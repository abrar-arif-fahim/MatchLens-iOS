"""Durable quota-only ledgers. No football responses, keys or scores are stored.

Local use takes an exclusive process lock and atomically replaces a JSON file.
GitHub use takes a lease and compares the blob SHA before every reservation;
the owner must initialize the state file/branch separately before activation.
"""

import base64
import copy
import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

from api_football_players import NoRedirects
from football_provider import ProviderError, QuotaBudget, aware_now, utc_now
from validate_match_schema import reject_duplicate_fields


DAILY_BUDGET = 60
MINUTE_BUDGET = 5
MAX_LEDGER_BYTES = 512 * 1024
FIELDS = {"version", "quota", "lease", "lastSuccessfulRefreshUtc", "lastSuccessfulSyncUtc",
          "matchHashes", "eventHashes", "haltReason", "trackedProviderIds", "reconcileNext", "reconcileCursor"}


class LedgerError(ProviderError):
    pass


def initial_state(clock=utc_now, daily_limit=DAILY_BUDGET, minute_limit=MINUTE_BUDGET):
    if type(daily_limit) is not int or not 1 <= daily_limit <= DAILY_BUDGET:
        raise LedgerError("The zero-cost worker allows at most 60 provider requests per day.")
    budget = QuotaBudget(daily_limit, minute_limit, clock=clock)
    return {"version": 1, "quota": budget.snapshot(), "lease": None,
            "lastSuccessfulRefreshUtc": None, "lastSuccessfulSyncUtc": None,
            "matchHashes": {}, "eventHashes": {}, "haltReason": None,
            "trackedProviderIds": [], "reconcileNext": False, "reconcileCursor": 0}


def validate_state(state, clock=utc_now, daily_limit=DAILY_BUDGET, minute_limit=MINUTE_BUDGET):
    # Upgrade only the known earlier quota-only schema, preserving spent calls
    # and access halts. Unknown schemas still fail closed.
    additions = {"trackedProviderIds": [], "reconcileNext": False, "reconcileCursor": 0}
    if isinstance(state, dict) and set(state) == FIELDS - set(additions):
        state = copy.deepcopy(state)
        state.update(additions)
    if not isinstance(state, dict) or set(state) != FIELDS or type(state["version"]) is not int or state["version"] != 1:
        raise LedgerError("Quota ledger schema is invalid; requests are disabled.")
    QuotaBudget(daily_limit, minute_limit, clock=clock).restore(state["quota"])
    for field in ("lastSuccessfulRefreshUtc", "lastSuccessfulSyncUtc"):
        if state[field] is not None:
            try:
                stamp = aware_now(datetime.fromisoformat(state[field].replace("Z", "+00:00")))
                if stamp > aware_now(clock()):
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                raise LedgerError("Quota ledger freshness timestamp is invalid.") from None
    for field in ("matchHashes", "eventHashes"):
        rows = state[field]
        if (not isinstance(rows, dict) or len(rows) > 2000
                or any(not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]{1,200}", key)
                       or not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for key, value in rows.items())):
            raise LedgerError("Only bounded identifiers and comparison hashes may enter the ledger.")
    if state["haltReason"] not in (None, "accessRestriction", "manualReview"):
        raise LedgerError("Quota halt state is invalid.")
    tracked = state["trackedProviderIds"]
    if (not isinstance(tracked, list) or len(tracked) > 2000
            or any(type(value) is not int or value <= 0 for value in tracked)
            or len(set(tracked)) != len(tracked) or type(state["reconcileNext"]) is not bool
            or type(state["reconcileCursor"]) is not int or state["reconcileCursor"] < 0):
        raise LedgerError("Tracked fixture references/reconciliation state are invalid.")
    lease = state["lease"]
    if lease is not None:
        try:
            if (not isinstance(lease, dict) or set(lease) != {"owner", "expiresAt"}
                    or not isinstance(lease["owner"], str) or not re.fullmatch(r"[0-9a-f]{32}", lease["owner"])):
                raise ValueError
            aware_now(datetime.fromisoformat(lease["expiresAt"]))
        except (ValueError, TypeError, KeyError):
            raise LedgerError("Quota lease is malformed.") from None
    return copy.deepcopy(state)


def roll_direct_api_day(state, clock=utc_now):
    """Direct API-Sports resets at UTC midnight; never use for RapidAPI accounts.

    Access/manual-review halts are sticky across midnight. A daily reset does not
    prove that plan access or permissions changed.
    """
    result = copy.deepcopy(state)
    now = aware_now(clock())
    quota = result["quota"]
    if quota["day"] < now.date().isoformat():
        attempts = quota["requestsUsed"]
        fresh = QuotaBudget(quota["dailyLimit"], quota["minuteLimit"], clock=clock).snapshot()
        fresh["requestsUsed"] = attempts
        fresh["blocked"] = result["haltReason"] is not None
        result["quota"] = fresh
    return result


class _Transaction:
    def __init__(self, ledger, state, persist):
        self.ledger, self.state, self.persist = ledger, state, persist

    def load(self):
        quota = copy.deepcopy(self.state["quota"])
        if self.state["haltReason"] is not None:
            quota["blocked"] = True
        return quota

    def save(self, quota):
        proposed = copy.deepcopy(self.state)
        proposed["quota"] = copy.deepcopy(quota)
        self._commit(proposed)

    def metadata(self):
        return {key: copy.deepcopy(self.state[key]) for key in FIELDS - {"quota", "lease", "version"}}

    def save_metadata(self, **changes):
        allowed = FIELDS - {"quota", "lease", "version"}
        if not set(changes) <= allowed:
            raise LedgerError("Only approved synchronization metadata may be saved.")
        proposed = copy.deepcopy(self.state)
        proposed.update(copy.deepcopy(changes))
        self._commit(proposed)

    def _commit(self, proposed):
        validate_state(proposed, self.ledger.clock, self.ledger.daily_limit, self.ledger.minute_limit)
        self.persist(proposed)
        self.state = proposed


class LocalQuotaLedger:
    durable = True

    def __init__(self, path, *, clock=utc_now, daily_limit=DAILY_BUDGET, minute_limit=MINUTE_BUDGET):
        self.path = Path(path).resolve()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.clock, self.daily_limit, self.minute_limit = clock, daily_limit, minute_limit
        initial_state(clock, daily_limit, minute_limit)  # Validate configuration, not initialize storage.

    def _write(self, state):
        encoded = json.dumps(state, sort_keys=True, allow_nan=False).encode("utf-8")
        if len(encoded) > MAX_LEDGER_BYTES:
            raise LedgerError("Quota ledger exceeded its metadata-only size limit.")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix="quota-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            # POSIX needs the directory sync as well for crash-durable rename.
            if os.name != "nt":
                descriptor = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except OSError:
            raise LedgerError("Could not durably save quota; no provider request is permitted.") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise LedgerError("Another quota user holds the lock; no overlap or automatic lock stealing.") from None
        try:
            with os.fdopen(descriptor, "w") as handle:
                handle.write(str(os.getpid()))
                handle.flush(); os.fsync(handle.fileno())
            yield
        finally:
            self.lock_path.unlink(missing_ok=True)

    def initialize(self):
        """Explicit first-time setup only; never overwrite existing/corrupt quota."""
        with self._lock():
            if self.path.exists():
                raise LedgerError("Ledger already exists; initialization cannot reset spent quota.")
            self._write(initial_state(self.clock, self.daily_limit, self.minute_limit))

    @contextmanager
    def exclusive(self):
        with self._lock():
            try:
                if self.path.stat().st_size > MAX_LEDGER_BYTES:
                    raise ValueError
                state = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_fields)
            except (OSError, ValueError, UnicodeError):
                raise LedgerError("Quota ledger is missing/corrupt; initialize or review it explicitly before requests.") from None
            state = validate_state(state, self.clock, self.daily_limit, self.minute_limit)
            refreshed = roll_direct_api_day(state, self.clock)
            if refreshed != state:
                self._write(refreshed)
            yield _Transaction(self, refreshed, self._write)


class GitHubQuotaLedger:
    """CAS-protected quota metadata in an owner-initialized repository state branch."""
    durable = True

    def __init__(self, repository, token, *, branch="matchlens-sync-state", path="quota/state.json",
                 opener=None, clock=utc_now, daily_limit=DAILY_BUDGET, minute_limit=MINUTE_BUDGET):
        if (not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
                or not isinstance(token, str) or not token or any(c.isspace() for c in token)
                or branch != "matchlens-sync-state" or path != "quota/state.json"):
            raise LedgerError("A repository token and the dedicated quota-state path are required.")
        self.repository, self._token, self.branch, self.path = repository, token, branch, path
        self.opener, self.clock = opener or build_opener(NoRedirects()), clock
        self.daily_limit, self.minute_limit = daily_limit, minute_limit
        initial_state(clock, daily_limit, minute_limit)
        self._active = False

    def _request(self, method, data=None):
        url = "https://api.github.com/repos/" + self.repository + "/contents/" + quote(self.path)
        if method == "GET":
            url += "?" + urlencode({"ref": self.branch})
        body = json.dumps(data).encode() if data is not None else None
        request = Request(url, data=body, method=method, headers={
            "Authorization": "Bearer " + self._token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "MatchLens-quota-ledger",
            "Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=20) as response:
                payload = response.read(MAX_LEDGER_BYTES * 2 + 1)
                if response.status not in (200, 201) or len(payload) > MAX_LEDGER_BYTES * 2:
                    raise ValueError
                result = json.loads(payload, object_pairs_hook=reject_duplicate_fields)
                if not isinstance(result, dict):
                    raise ValueError
                return result
        except (HTTPError, URLError, OSError, ValueError, UnicodeError):
            raise LedgerError("GitHub quota ledger read/CAS failed; no retry or provider request is allowed.") from None

    def _read(self):
        payload = self._request("GET")
        try:
            if payload.get("type") != "file" or payload.get("encoding") != "base64":
                raise ValueError
            sha = payload["sha"]
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
                raise ValueError
            encoded = base64.b64decode("".join(payload["content"].split()), validate=True)
            if len(encoded) > MAX_LEDGER_BYTES:
                raise ValueError
            state = json.loads(encoded, object_pairs_hook=reject_duplicate_fields)
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise LedgerError("GitHub ledger is missing or malformed; owner setup is required.") from None
        return validate_state(state, self.clock, self.daily_limit, self.minute_limit), sha

    def _cas(self, state, sha):
        payload = self._request("PUT", {"message": "Record MatchLens quota reservation",
            "content": base64.b64encode(json.dumps(state, sort_keys=True, allow_nan=False).encode()).decode(),
            "sha": sha, "branch": self.branch})
        content = payload.get("content") if isinstance(payload, dict) else None
        new_sha = content.get("sha") if isinstance(content, dict) else None
        if not isinstance(new_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", new_sha):
            raise LedgerError("GitHub did not confirm the quota reservation; requests are disabled.")
        return new_sha

    @contextmanager
    def exclusive(self):
        if self._active:
            raise LedgerError("Quota lease is already active in this process.")
        state, sha = self._read()
        now = aware_now(self.clock())
        if state["lease"] is not None and aware_now(datetime.fromisoformat(state["lease"]["expiresAt"])) > now:
            raise LedgerError("Another worker owns the quota lease; this run must stop.")
        owner = uuid.uuid4().hex
        state = roll_direct_api_day(state, self.clock)
        state["lease"] = {"owner": owner, "expiresAt": (now + timedelta(minutes=10)).isoformat()}
        sha = self._cas(state, sha)  # Atomic lock acquisition or fail closed.
        self._active = True

        def persist(proposed):
            nonlocal sha
            if (proposed["lease"] is None or proposed["lease"]["owner"] != owner
                    or aware_now(self.clock()) >= aware_now(datetime.fromisoformat(proposed["lease"]["expiresAt"]))):
                raise LedgerError("Quota lease expired; no provider request may proceed.")
            sha = self._cas(proposed, sha)

        transaction = _Transaction(self, state, persist)
        try:
            yield transaction
        finally:
            self._active = False
            released = copy.deepcopy(transaction.state)
            released["lease"] = None
            self._cas(released, sha)  # A release failure stays fail-closed until expiry.

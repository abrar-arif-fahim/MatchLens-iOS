"""Bounded server-only API-Football requests; never persist response data.

The client has no automatic retries, pagination, scheduling or Firebase access.
Use one shared quota instance per worker; a production scheduler additionally
needs a durable, atomic account-wide budget before it can be enabled.
"""

import json
from collections import deque
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from api_football_players import NoRedirects, read_api_key
from validate_match_schema import reject_duplicate_fields


ENDPOINTS = {"/status", "/leagues", "/teams", "/players", "/fixtures", "/fixtures/events",
             "/fixtures/lineups", "/fixtures/statistics", "/standings"}
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class ProviderError(ValueError):
    """Only our safe diagnostics, never exception/response/header contents."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class QuotaExceeded(ProviderError):
    pass


def free_subscription_summary(data):
    """Only subscription/quota fields; account identity is never returned."""
    if not isinstance(data, dict) or data.get("errors") not in ({}, []):
        raise ProviderError("Subscription status was unavailable; free-only verification stopped.")
    response = data.get("response")
    subscription = response.get("subscription") if isinstance(response, dict) else None
    counters = response.get("requests") if isinstance(response, dict) else None
    if not isinstance(subscription, dict) or not isinstance(counters, dict):
        raise ProviderError("Subscription status is incomplete; free-only verification stopped.")
    if (not isinstance(subscription.get("plan"), str) or subscription["plan"].strip().casefold() != "free"
            or subscription.get("active") is not True):
        raise ProviderError("An active Free subscription was not confirmed; no football endpoint was requested.")
    used, limit = counters.get("current"), counters.get("limit_day")
    if type(used) is not int or used < 0 or type(limit) is not int or limit <= 0 or used > limit:
        raise ProviderError("Subscription quota counters are incomplete or inconsistent.")
    return {"plan": "Free", "active": True, "requestsUsed": used, "dailyLimit": limit}


def utc_now():
    return datetime.now(timezone.utc)


def aware_now(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ProviderError("Quota clock must provide a timezone-aware datetime.")
    return value.astimezone(timezone.utc)


class QuotaBudget:
    """Conservative per-process ceilings, further limited by provider headers."""

    def __init__(self, daily_limit=100, per_minute_limit=10, clock=None):
        if any(type(n) is not int or n < 1 for n in (daily_limit, per_minute_limit)):
            raise ProviderError("Daily and per-minute budgets must be positive integers.")
        self.daily_limit, self.per_minute_limit = daily_limit, per_minute_limit
        self.clock = clock or utc_now
        self.day = None
        self.daily_used = self.requests_used = 0
        self.minute_attempts = deque()
        self.provider_daily_remaining = None
        self.provider_minute_remaining = None
        self.provider_minute_observed = None
        self.blocked = False
        self.last_now = None

    def _time(self, now=None):
        now = aware_now(self.clock() if now is None else now)
        if self.last_now is not None and now < self.last_now:
            raise QuotaExceeded("Clock moved backwards; pause requests and review the worker clock.")
        self.last_now = now
        if self.day != now.date():
            self.day, self.daily_used = now.date(), 0
            # A local date change does not prove the provider's daily reset.
        while self.minute_attempts and (now - self.minute_attempts[0]).total_seconds() >= 60:
            self.minute_attempts.popleft()
        if self.provider_minute_observed is not None and (now - self.provider_minute_observed).total_seconds() >= 60:
            self.provider_minute_remaining = self.provider_minute_observed = None
        return now

    def reserve(self, now=None):
        now = self._time(now)
        if self.blocked:
            raise QuotaExceeded("Provider rate/quota restriction halted this worker; no automatic retry is allowed.")
        if self.daily_used >= self.daily_limit or self.provider_daily_remaining == 0:
            raise QuotaExceeded("Daily API request budget is exhausted; no request was issued.")
        if len(self.minute_attempts) >= self.per_minute_limit or self.provider_minute_remaining == 0:
            raise QuotaExceeded("Per-minute API request budget is exhausted; no request was issued.")
        self.daily_used += 1
        self.requests_used += 1
        self.minute_attempts.append(now)
        if self.provider_daily_remaining is not None:
            self.provider_daily_remaining = max(0, self.provider_daily_remaining - 1)
        if self.provider_minute_remaining is not None:
            self.provider_minute_remaining = max(0, self.provider_minute_remaining - 1)

    def observe(self, headers, now=None):
        now = self._time(now)
        # Header field names are case-insensitive, including with fake transports.
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        for header, attribute, limit in (
            ("x-ratelimit-requests-remaining", "provider_daily_remaining", self.daily_limit),
            ("x-ratelimit-remaining", "provider_minute_remaining", self.per_minute_limit),
        ):
            value = headers.get(header)
            if value is not None and value.isascii() and value.isdigit():
                available = int(value)
                if attribute == "provider_daily_remaining":
                    account_limit = headers.get("x-ratelimit-requests-limit")
                    if account_limit is not None and account_limit.isascii() and account_limit.isdigit():
                        # Keep the difference (e.g. 100-60=40) for other/manual
                        # consumers. Remaining reflects their calls as well.
                        available = max(0, available - max(0, int(account_limit) - self.daily_limit))
                number = min(available, limit)
                current = getattr(self, attribute)
                setattr(self, attribute, number if current is None else min(current, number))
                if attribute == "provider_minute_remaining":
                    self.provider_minute_observed = now

    def snapshot(self):
        """Quota metadata only, for an exclusive account-wide ledger; no responses."""
        self._time()
        return {"version": 1, "dailyLimit": self.daily_limit, "minuteLimit": self.per_minute_limit,
                "day": self.day.isoformat(), "dailyUsed": self.daily_used, "requestsUsed": self.requests_used,
                "minuteAttempts": [value.isoformat() for value in self.minute_attempts],
                "providerDailyRemaining": self.provider_daily_remaining,
                "providerMinuteRemaining": self.provider_minute_remaining,
                "providerMinuteObserved": self.provider_minute_observed.isoformat() if self.provider_minute_observed else None,
                "blocked": self.blocked, "lastNow": self.last_now.isoformat()}

    def restore(self, state):
        """Restore validated counters before making requests; never merge worker ledgers."""
        fields = {"version", "dailyLimit", "minuteLimit", "day", "dailyUsed", "requestsUsed", "minuteAttempts",
                  "providerDailyRemaining", "providerMinuteRemaining", "providerMinuteObserved", "blocked", "lastNow"}
        try:
            if not isinstance(state, dict) or set(state) != fields:
                raise ValueError
            if (type(state["version"]) is not int or state["version"] != 1
                    or type(state["dailyLimit"]) is not int or state["dailyLimit"] != self.daily_limit
                    or type(state["minuteLimit"]) is not int or state["minuteLimit"] != self.per_minute_limit
                    or type(state["dailyUsed"]) is not int or not 0 <= state["dailyUsed"] <= self.daily_limit
                    or type(state["requestsUsed"]) is not int or not state["dailyUsed"] <= state["requestsUsed"] <= 10**12
                    or type(state["blocked"]) is not bool):
                raise ValueError
            last_now = aware_now(datetime.fromisoformat(state["lastNow"]))
            if last_now.date().isoformat() != state["day"]:
                raise ValueError
            values = state["minuteAttempts"]
            if not isinstance(values, list) or len(values) > self.per_minute_limit:
                raise ValueError
            attempts = [aware_now(datetime.fromisoformat(value)) for value in values]
            if any(value > last_now or (last_now - value).total_seconds() >= 60 for value in attempts):
                raise ValueError
            if attempts != sorted(attempts):
                raise ValueError
            for key, limit in (("providerDailyRemaining", self.daily_limit), ("providerMinuteRemaining", self.per_minute_limit)):
                if state[key] is not None and (type(state[key]) is not int or not 0 <= state[key] <= limit):
                    raise ValueError
            observed = state["providerMinuteObserved"]
            observed = aware_now(datetime.fromisoformat(observed)) if observed is not None else None
            if (observed is None) != (state["providerMinuteRemaining"] is None) or (observed is not None and observed > last_now):
                raise ValueError
            if aware_now(self.clock()) < last_now:
                raise ValueError
        except (ValueError, TypeError, KeyError, OverflowError):
            raise ProviderError("Quota ledger is invalid or incompatible; no requests were allowed.") from None
        self.day, self.daily_used, self.requests_used = last_now.date(), state["dailyUsed"], state["requestsUsed"]
        self.minute_attempts = deque(attempts)
        self.provider_daily_remaining = state["providerDailyRemaining"]
        self.provider_minute_remaining, self.provider_minute_observed = state["providerMinuteRemaining"], observed
        self.blocked, self.last_now = state["blocked"], last_now
        return self

    @property
    def remaining(self):
        self._time()
        daily = self.daily_limit - self.daily_used
        minute = self.per_minute_limit - len(self.minute_attempts)
        return {"daily": min(daily, self.provider_daily_remaining) if self.provider_daily_remaining is not None else daily,
                "minute": min(minute, self.provider_minute_remaining) if self.provider_minute_remaining is not None else minute,
                "halted": self.blocked}


def validate_envelope(data, expected_page=None):
    if not isinstance(data, dict) or not isinstance(data.get("errors"), (dict, list)):
        raise ProviderError("Provider response has an invalid envelope.")
    if data["errors"]:
        # Inspect only for a safe category; never return the raw error content.
        text = json.dumps(data["errors"]).casefold()
        if any(word in text for word in ("quota", "limit", "requests")):
            raise QuotaExceeded("Provider reported exhausted quota or a rate limit; requests stopped.")
        if any(word in text for word in ("plan", "subscription", "access", "free")):
            raise ProviderError("Provider subscription/season access restriction; no fallback request was made.")
        raise ProviderError("Provider rejected this request; inspect permitted parameters in the dashboard.")
    records, paging = data.get("response"), data.get("paging")
    if not isinstance(records, list) or type(data.get("results")) is not int or data["results"] != len(records):
        raise ProviderError("Provider response results do not match its record array.")
    if (not isinstance(paging, dict) or type(paging.get("current")) is not int
            or type(paging.get("total")) is not int or not 1 <= paging["current"] <= paging["total"]
            or (expected_page is not None and paging["current"] != expected_page)):
        raise ProviderError("Provider pagination is invalid or does not match the requested page.")
    return data


class ApiFootballClient:
    def __init__(self, api_key, budget, opener=None, clock=None, timeout=20, before_request=None):
        if (not isinstance(api_key, str) or not api_key or len(api_key) > 512
                or any(c.isspace() or ord(c) < 32 for c in api_key)):
            raise ProviderError("A valid existing API-Football key is required; credentials were not printed.")
        if not isinstance(budget, QuotaBudget) or type(timeout) not in (int, float) or not 0 < timeout <= 30:
            raise ProviderError("A quota budget and a request timeout of at most 30 seconds are required.")
        self._api_key, self.budget = api_key, budget
        self.opener = opener or build_opener(NoRedirects())
        self.clock = clock or budget.clock
        self.timeout = timeout
        if before_request is not None and not callable(before_request):
            raise ProviderError("The pre-request quota-ledger hook must be callable.")
        self.before_request = before_request
        self.requests_used = 0
        self.last_http_status = None

    def get(self, endpoint, params):
        if not isinstance(endpoint, str) or endpoint not in ENDPOINTS or not isinstance(params, dict) or len(params) > 12:
            raise ProviderError("Only the reviewed football endpoints and bounded parameter objects are allowed.")
        if endpoint == "/status" and params:
            raise ProviderError("Subscription inspection takes no parameters.")
        for key, value in params.items():
            if (not isinstance(key, str) or not key or len(key) > 32
                    or any(word in key.lower() for word in ("key", "token", "auth", "password"))
                    or type(value) not in (str, int) or len(str(value)) > 200
                    or any(ord(c) < 32 for c in str(value)) or self._api_key in str(value)):
                raise ProviderError("Request parameters are invalid or may contain credentials.")
        page = params.get("page", 1)
        if type(page) is not int or page < 1:
            raise ProviderError("Page must be a positive integer.")
        request = Request("https://v3.football.api-sports.io" + endpoint + "?" + urlencode(params),
            headers={"x-apisports-key": self._api_key, "User-Agent": "MatchLensUniversityProject/2.0 (bounded server data preview)"})
        self.budget.reserve(self.clock())
        self.requests_used += 1
        self.last_http_status = None
        # A scheduler can durably save the reservation before any HTTP request.
        # Losing this save must stop the request rather than reset the budget.
        if self.before_request is not None:
            try:
                self.before_request()
            except Exception:
                raise ProviderError("Could not durably reserve quota; no HTTP request was issued.") from None
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                self.last_http_status = response.status
                self.budget.observe(response.headers, self.clock())
                if response.status != 200:
                    if response.status == 429:
                        self.budget.blocked = True
                    raise ProviderError("Provider returned a non-success HTTP status; no retry was made.", response.status)
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ProviderError("Provider response exceeded the safe in-memory size limit.")
                data = json.loads(body, object_pairs_hook=reject_duplicate_fields)
            return free_subscription_summary(data) if endpoint == "/status" else validate_envelope(data, expected_page=page)
        except HTTPError as error:
            self.last_http_status = error.code
            self.budget.observe(error.headers, self.clock())
            error.close()
            if error.code == 429:
                self.budget.blocked = True
                raise QuotaExceeded("HTTP 429: provider quota/rate restriction; worker stopped without retry.", 429) from None
            raise ProviderError("Provider HTTP error; check subscription, permissions and endpoint access. No retry was made.", error.code) from None
        except QuotaExceeded:
            self.budget.blocked = True
            raise
        except ProviderError:
            raise
        except (URLError, OSError, HTTPException, TimeoutError):
            raise ProviderError("Provider connection failed or timed out; no automatic retry was made.") from None
        except (ValueError, UnicodeError, RecursionError, TypeError):
            raise ProviderError("Provider returned invalid or unsupported JSON; raw details were hidden.") from None

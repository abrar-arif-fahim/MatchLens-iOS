"""Explicit max-ten-request Free plan access check. No stored responses or writes."""

import argparse
from pathlib import Path

from football_provider import ApiFootballClient, ProviderError, QuotaBudget, read_api_key
from football_scope import inspect_competition


def verify_access(client, *, season=2026, max_requests=10):
    if type(season) is not int or not 2022 <= season <= 2026 or type(max_requests) is not int or not 1 <= max_requests <= 10:
        raise ProviderError("Choose a season from 2022 to 2026 and a maximum of 1 to 10 requests.")
    results = []
    used_before = client.requests_used
    fixture_id = None
    query = [("subscription", "/status", {}), ("competition", "/leagues", {"id": 140}),
             ("fixtures", "/fixtures", {"league": 140, "season": season, "from": f"{season}-12-01", "to": f"{season}-12-05", "timezone": "UTC"}),
             ("live", "/fixtures", {"live": "39-140-78-135-61", "timezone": "UTC"}),
             ("teams", "/teams", {"league": 140, "season": season}),
             ("players", "/players", {"league": 140, "season": season, "page": 1}),
             ("standings", "/standings", {"league": 140, "season": season}),
             ("events", "/fixtures/events", None), ("statistics", "/fixtures/statistics", None),
             ("lineups", "/fixtures/lineups", None)]
    for label, endpoint, params in query:
        if client.requests_used - used_before >= max_requests:
            break
        if params is None:
            if fixture_id is None:
                results.append({"endpoint": label, "status": "NOT TESTED", "reason": "No validated fixture ID was available."})
                continue
            params = {"fixture": fixture_id}
        try:
            data = client.get(endpoint, params)
            if endpoint == "/status":
                client.budget.observe({"x-ratelimit-requests-limit": str(data["dailyLimit"]),
                                       "x-ratelimit-requests-remaining": str(data["dailyLimit"] - data["requestsUsed"])})
                results.append({"endpoint": label, "status": "FREE VERIFIED", "http": client.last_http_status,
                                "dailyLimit": data["dailyLimit"], "accountRequestsUsed": data["requestsUsed"]})
                if data["requestsUsed"] >= data["dailyLimit"]:
                    raise ProviderError("Account quota exhausted; verification stopped.")
            else:
                rows = data["response"]
                if label == "competition":
                    if len(rows) != 1 or inspect_competition(rows[0], 140)["identityStatus"] != "VERIFIED":
                        raise ProviderError("Competition ID/name/country/type could not be verified; requests stopped.")
                results.append({"endpoint": label, "status": "ACCESSIBLE" if rows else "ACCESSIBLE; EMPTY",
                                "http": client.last_http_status, "returned": len(rows),
                                "complete": data["paging"]["total"] == 1})
                if label == "fixtures":
                    for row in rows:
                        if not isinstance(row, dict) or not isinstance(row.get("league"), dict):
                            continue
                        league, fixture = row["league"], row.get("fixture")
                        if (type(league.get("id")) is int and league["id"] == 140
                                and type(league.get("season")) is int and league["season"] == season
                                and isinstance(fixture, dict) and type(fixture.get("id")) is int and fixture["id"] > 0):
                            fixture_id = fixture["id"]
                            break
        except ProviderError as error:
            results.append({"endpoint": label, "status": "BLOCKED", "http": client.last_http_status,
                            "reason": str(error)})  # Client exposes only its own safe diagnostics.
            break  # No automatic fallback, retry or further endpoint after failure.
    return {"checks": results, "requests": client.requests_used - used_before, "storedRecords": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--verify", action="store_true", help="Explicitly authorize read-only provider requests.")
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--max-requests", type=int, default=10)
    parser.add_argument("--ledger", type=Path, default=Path(__file__).resolve().parent.parent / ".build" / "free-api-quota.json")
    parser.add_argument("--initialize-ledger", action="store_true", help="Explicit first-time setup; cannot overwrite spent quota.")
    parser.add_argument("--review-restriction", action="store_true", help="Explicitly authorize a new access review, preserving every spent reservation and limit.")
    args = parser.parse_args(argv)
    if not args.verify:
        print("OFFLINE: no credentials read, requests, imports or billing changes. Use --verify explicitly.")
        return 0
    if not 1 <= args.max_requests <= 10 or not 2022 <= args.season <= 2026:
        parser.error("Budget must be 1..10 and season 2022..2026.")
    key = read_api_key()
    if not key:
        return 1
    from football_quota_ledger import LocalQuotaLedger
    ledger = LocalQuotaLedger(args.ledger)
    try:
        if args.initialize_ledger:
            ledger.initialize()
        with ledger.exclusive() as transaction:
            halt = transaction.metadata()["haltReason"]
            if halt == "accessRestriction" and args.review_restriction:
                quota = transaction.load()
                quota["blocked"] = False
                transaction.save(quota)
                transaction.save_metadata(haltReason=None)
                print("Explicit access review requested; spent quota and provider remaining limits preserved.")
            elif halt is not None:
                raise ProviderError("Quota ledger is halted; review access restrictions before any new request.")
            budget = QuotaBudget(daily_limit=60, per_minute_limit=5).restore(transaction.load())
            client = ApiFootballClient(key, budget, before_request=lambda: transaction.save(budget.snapshot()))
            try:
                result = verify_access(client, season=args.season, max_requests=args.max_requests)
            finally:
                transaction.save(budget.snapshot())
            if any(row["status"] == "BLOCKED" for row in result["checks"]):
                transaction.save_metadata(haltReason="accessRestriction")
    except ProviderError as error:
        print("BLOCKED: " + str(error))
        return 1
    for row in result["checks"]:
        text = f"{row['endpoint']}: {row['status']} | HTTP {row.get('http', 'not requested')}"
        if "returned" in row:
            text += f" | records returned {row['returned']} | complete {row['complete']}"
        if "dailyLimit" in row:
            text += f" | account daily limit {row['dailyLimit']} | account usage {row['accountRequestsUsed']}"
        print(text)
        if "reason" in row:
            print("  " + row["reason"])
    print(f"API requests attempted: {result['requests']}/{args.max_requests}. No fallback or retries.")
    print("No provider datasets saved, Firebase operations or billing changes.")
    return 1 if any(row["status"] == "BLOCKED" for row in result["checks"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())

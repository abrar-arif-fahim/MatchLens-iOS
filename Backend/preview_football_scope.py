"""Inspect initial football coverage only on explicit request; never save responses."""

import argparse

from api_football_players import read_api_key
from football_provider import ApiFootballClient, ProviderError, QuotaBudget
from football_scope import SCOPE, inspect_competition


def request_limit(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Request limit must be an integer from 1 to 6.") from None
    if str(number) != value or not 1 <= number <= 6:
        raise argparse.ArgumentTypeError("Request limit must be an integer from 1 to 6.")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--verify-competitions", action="store_true", help="Explicitly allow up to six read-only /leagues lookups.")
    parser.add_argument("--max-requests", type=request_limit, default=6, help="Hard request ceiling, from 1 to 6; no retries.")
    args = parser.parse_args(argv)
    print("Initial candidates: men's senior Big Five leagues and historical World Cup editions.")
    print("Provider ID | Expected name | Country | Type | Team kind | Requested season tokens")
    for provider_id, entry in SCOPE.items():
        print(f"{provider_id} | {entry['name']} | {entry['country']} | {entry['type']} | "
              f"{entry['teamKind']} | {','.join(map(str, entry['seasons']))}")
    if not args.verify_competitions:
        print("OFFLINE ONLY: candidate IDs are not new verified mappings. API requests attempted: 0.")
        print("Use --verify-competitions --max-requests 6 for a bounded, in-memory inspection.")
        return 0
    key = read_api_key()
    if not key:
        print("ERROR: Existing API-Football configuration is unavailable. Requests attempted: 0.")
        return 1
    client = ApiFootballClient(key, QuotaBudget(daily_limit=args.max_requests, per_minute_limit=args.max_requests))
    review_count = 0
    inspected = 0
    try:
        for provider_id in list(SCOPE)[:args.max_requests]:
            print(f"\nGET /leagues?id={provider_id}")
            response = client.get("/leagues", {"id": provider_id})
            print(f"HTTP status: {client.last_http_status}")
            if len(response["response"]) != 1 or response["paging"] != {"current": 1, "total": 1}:
                print("REVIEW REQUIRED: exactly one complete competition result was not returned. No extra page requested.")
                review_count += 1
                continue
            result = inspect_competition(response["response"][0], provider_id, api_key=key)
            inspected += 1
            identity = result["identity"]
            print("Provider ID | Returned name | Country | Type | Identity | Men's senior scope")
            print(f"{identity['id']} | {identity['name']} | {identity['country']} | {identity['type']} | "
                  f"{result['identityStatus']} | {result['scopeStatus']}")
            for issue in result["issues"]:
                print("  REVIEW REQUIRED: " + issue)
            print("Season token | Listed | Start | End | Endpoint access")
            for season in result["seasons"]:
                print(f"{season['season']} | {season['listed']} | {season['start']} | {season['end']} | {season['seasonAccess']}")
                coverage = season["coverage"]
                print("  Coverage flags (provider metadata, not plan authorization):")
                if not coverage:
                    print("    unavailable")
                for name, value in coverage.items():
                    if isinstance(value, dict):
                        for item, flag in value.items():
                            print(f"    {name}.{item}: {flag}")
                    else:
                        print(f"    {name}: {value}")
                for issue in season["issues"]:
                    print("  Season REVIEW REQUIRED: " + issue)
            if result["scopeStatus"] != "VERIFIED" or any(season["issues"] for season in result["seasons"]):
                review_count += 1
        print(f"\nCompetition records inspected: {inspected}; requiring review: {review_count}.")
    except ProviderError as error:
        print(f"ERROR: {error}")
        print(f"HTTP status: {client.last_http_status if client.last_http_status is not None else 'unavailable'}")
        print("Remaining lookups cancelled; no retry or fallback was attempted.")
        return 1
    except KeyboardInterrupt:
        print("Inspection cancelled. No verification result is claimed for remaining candidates.")
        return 1
    finally:
        print(f"API requests attempted: {client.requests_used}/{args.max_requests}; last HTTP status: {client.last_http_status}.")
        print("Season listing/coverage does not prove access under this account's subscription.")
        print("PREVIEW ONLY: no response data, mappings, files or Firebase records saved.")
    return 1 if review_count else 0


if __name__ == "__main__":
    raise SystemExit(main())

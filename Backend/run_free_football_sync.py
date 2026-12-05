"""One opt-in, free-runner football refresh. No Firebase writes or deployment.

The provider feed remains private in memory. Publication/delivery is deliberately
disabled while rights and the delivery contract remain unapproved.
"""

import argparse
import json
import os
from pathlib import Path

from competition_mapping import load_verified_catalog
from football_feed import FootballDataService, LiveMatchEngine, digest
from football_identity_sync import verified_mapping
from football_provider import ApiFootballClient, ProviderError, QuotaBudget
from football_quota_ledger import GitHubQuotaLedger, LedgerError
from validate_match_schema import ValidationError, reject_duplicate_fields


ROOT = Path(__file__).resolve().parent.parent


def zero_cost_guard(environment):
    # Private repositories require account-wide usage/billing inspection. No
    # automatic execution there is claimed to be zero-cost by this implementation.
    if environment.get("MATCHLENS_SYNC_ENABLED") != "true":
        return "DISABLED: kill switch is off."
    if environment.get("MATCHLENS_ZERO_COST_VERIFIED") != "true":
        return "BLOCKED: owner must verify the free runner configuration first."
    if environment.get("MATCHLENS_REPOSITORY_PUBLIC") != "true":
        return "BLOCKED: only a verified public repository with standard Ubuntu runners is supported."
    if environment.get("GITHUB_EVENT_NAME") not in {"workflow_dispatch", "schedule"}:
        return "BLOCKED: only approved manual or scheduled Actions runs are permitted."
    if environment.get("MATCHLENS_CONFIRM_RUN") != "RUN_READ_ONLY":
        return "BLOCKED: explicit read-only execution approval is absent."
    return None


def load_config(path):
    path = Path(path).resolve()
    if not path.is_relative_to(ROOT):
        raise ValidationError("Reviewed configuration must be inside the repository checkout.")
    with path.open(encoding="utf-8-sig") as handle:
        config = json.load(handle, object_pairs_hook=reject_duplicate_fields)
    fields = {"scopeReviews", "teamMappings", "teamKinds", "teamsFile", "competitionCatalog", "rightsEvidence"}
    if not isinstance(config, dict) or set(config) != fields:
        raise ValidationError("Supply the exact reviewed free-sync configuration; no invented defaults.")
    if not isinstance(config["rightsEvidence"], str) or not config["rightsEvidence"].strip():
        raise ValidationError("Provider usage rights must be reviewed before automatic retrieval.")
    if not isinstance(config["scopeReviews"], list) or not isinstance(config["teamKinds"], dict):
        raise ValidationError("Reviewed scope and team classifications are required.")
    reviews = {}
    for row in config["scopeReviews"]:
        if not isinstance(row, dict) or type(row.get("providerId")) is not int or row["providerId"] in reviews:
            raise ValidationError("Invalid or duplicated scope review.")
        reviews[row["providerId"]] = row
    references = []
    for key in ("teamsFile", "competitionCatalog"):
        if not isinstance(config[key], str):
            raise ValidationError("Reviewed reference path must be a string.")
        reference = (ROOT / config[key]).resolve()
        if not reference.is_relative_to(ROOT) or reference.suffix != ".json":
            raise ValidationError("Reviewed references must remain JSON files inside the checkout.")
        references.append(reference)
    with references[0].open(encoding="utf-8-sig") as handle:
        teams = json.load(handle, object_pairs_hook=reject_duplicate_fields)
    if not isinstance(teams, dict) or set(teams) != {"teams"}:
        raise ValidationError("Only prepared CC0 teams are accepted.")
    return config, reviews, verified_mapping(config["teamMappings"], "teams"), teams["teams"], load_verified_catalog(references[1])


def run_once(service, ledger):
    """One quota-reserved engine invocation; no retry or provider data persistence.

    Persist only digest comparisons and freshness metadata, never scores/events.
    No last-successful *delivery* value is written because delivery stays disabled.
    """
    client = service.client
    with ledger.exclusive() as transaction:
        client.budget.restore(transaction.load())
        metadata = transaction.metadata()
        if metadata["haltReason"] is not None:
            raise LedgerError("Worker is halted pending manual review; no request was issued.")
        previous_hook = client.before_request
        def reserve():
            if previous_hook is not None:
                previous_hook()
            transaction.save(client.budget.snapshot())
        client.before_request = reserve
        try:
            engine = LiveMatchEngine(service)
            # Operational IDs only: these placeholders are never output as match
            # records or displayed as scores. They select one reconciliation call.
            engine.matches = {"match_api_football_fixture_" + str(value): {
                "matchId": "match_api_football_fixture_" + str(value),
                "sourceMatchId": str(value), "status": "live"}
                for value in metadata["trackedProviderIds"]}
            engine._reconcile = metadata["reconcileNext"]
            engine._cursor = metadata["reconcileCursor"]
            result = engine.tick()
            transaction.save(client.budget.snapshot())
            if result["status"] == "ERROR":
                client.budget.blocked = True
                transaction.save(client.budget.snapshot())
                transaction.save_metadata(haltReason="manualReview")
                return {"status": "ERROR", "requests": client.requests_used, "delivery": "DISABLED"}
            if result["status"] != "OK":
                return {"status": result["status"], "requests": client.requests_used, "delivery": "DISABLED"}
            match_hashes = metadata["matchHashes"]
            event_hashes = metadata["eventHashes"]
            match_changes = event_changes = 0
            for entry in result["changes"]:
                match = entry["match"]
                key, value = match["matchId"], digest(match)
                if match_hashes.get(key) != value:
                    match_changes += 1
                match_hashes[key] = value
            for event in result.get("eventChanges", []):
                key, value = event["eventId"], digest(event)
                if event_hashes.get(key) != value:
                    event_changes += 1
                event_hashes[key] = value
            transaction.save_metadata(matchHashes=match_hashes, eventHashes=event_hashes,
                                      lastSuccessfulRefreshUtc=result["lastSuccessfulRefreshUtc"],
                                      trackedProviderIds=sorted(int(row["sourceMatchId"]) for row in engine.matches.values()
                                                               if row["status"] == "live"),
                                      reconcileNext=engine._reconcile, reconcileCursor=engine._cursor)
            return {"status": "READ-ONLY REFRESH", "requests": client.requests_used,
                    "changedMatches": match_changes, "changedEvents": event_changes,
                    "activeMatches": result.get("activeTracked", 0), "delivery": "DISABLED",
                    "lastSuccessfulRefreshUtc": result["lastSuccessfulRefreshUtc"],
                    "lastSuccessfulSyncUtc": metadata["lastSuccessfulSyncUtc"]}
        finally:
            client.before_request = previous_hook
            # Even failing observations consume the durably reserved call.
            transaction.save(client.budget.snapshot())


def main(argv=None, environment=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", action="store_true", help="Explicitly request one guarded read-only run.")
    parser.add_argument("--config", default="Backend/input/free_sync_reviewed.json")
    args = parser.parse_args(argv)
    environment = os.environ if environment is None else environment
    if not args.run:
        print("DISABLED: no run requested. Provider delivery and schedules remain inactive.")
        return 0
    blocked = zero_cost_guard(environment)
    if blocked:
        print(blocked)
        return 1
    try:
        config, reviews, mapping, teams, catalog = load_config(ROOT / args.config)
        key = environment.get("API_FOOTBALL_KEY")
        token = environment.get("GITHUB_TOKEN")
        budget = QuotaBudget(daily_limit=60, per_minute_limit=5)
        client = ApiFootballClient(key, budget)
        ledger = GitHubQuotaLedger(environment.get("GITHUB_REPOSITORY"), token)
        service = FootballDataService(client, mapping, teams, catalog,
                                      scope_reviews=reviews, team_kinds=config["teamKinds"])
        result = run_once(service, ledger)
        # Only bounded operational metadata is logged, never raw SDK/provider data.
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "READ-ONLY REFRESH" else 1
    except (OSError, ValueError, ProviderError, ValidationError):
        print("BLOCKED: configuration, permissions or quota could not be verified; no fallback or delivery was attempted.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

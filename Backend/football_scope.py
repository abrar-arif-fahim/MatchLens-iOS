"""Initial men's senior football scope; provider IDs are lookup candidates only.

This module makes no requests and never creates competition mappings. The older
cup/friendly mappings are intentionally left intact outside this active scope.
"""

import copy
from datetime import datetime, timezone

from preview_api_football_competition import normalize_name, safe_text, MAX_SEASON_SPAN_DAYS
from validate_competition_schema import parse_date
from validate_match_schema import ValidationError


SCOPE = {
    39: {"name": "Premier League", "country": "England", "type": "League", "teamKind": "club", "seasons": (2026,)},
    140: {"name": "La Liga", "country": "Spain", "type": "League", "teamKind": "club", "seasons": (2026,)},
    78: {"name": "Bundesliga", "country": "Germany", "type": "League", "teamKind": "club", "seasons": (2026,)},
    135: {"name": "Serie A", "country": "Italy", "type": "League", "teamKind": "club", "seasons": (2026,)},
    61: {"name": "Ligue 1", "country": "France", "type": "League", "teamKind": "club", "seasons": (2026,)},
    1: {"name": "World Cup", "country": "World", "type": "Cup", "teamKind": "national", "seasons": (2022, 2026)},
}


class ScopeError(ValidationError):
    """The requested competition, season or team category is outside app scope."""


def scope_entry(provider_id, season=None, live=False):
    if type(provider_id) is not int or provider_id not in SCOPE:
        raise ScopeError("Competition is outside the initial Big Five plus men's World Cup scope.")
    entry = SCOPE[provider_id]
    if season is not None and (type(season) is not int or season not in entry["seasons"]):
        raise ScopeError("Season is outside the reviewed initial request scope.")
    if type(live) is not bool or (live and entry["teamKind"] != "club"):
        raise ScopeError("Live updates are restricted to the five domestic leagues; World Cup editions are historical browsing.")
    return copy.deepcopy(entry)


def reviewed_men_evidence(evidence, provider_id):
    """Check explicit review evidence, not the truth of a caller's assertion.

    /leagues has no universal gender field. Exact names are insufficient proof;
    a reviewed independent source must establish men's senior club/national scope.
    """
    entry = scope_entry(provider_id)
    text = evidence.get("evidence") if isinstance(evidence, dict) else None
    return (isinstance(evidence, dict) and type(evidence.get("providerId")) is int
            and evidence["providerId"] == provider_id and evidence.get("gender") == "men"
            and evidence.get("level") == "senior" and evidence.get("teamKind") == entry["teamKind"]
            and isinstance(text, str) and 1 <= len(text.strip()) <= 2000
            and not any(ord(character) < 32 for character in text))


def inspect_competition(record, provider_id, men_evidence=None, today=None, api_key=None):
    """Return a small in-memory inspection, with access and identity kept separate."""
    expected = scope_entry(provider_id)
    today = datetime.now(timezone.utc).date() if today is None else today
    record = record if isinstance(record, dict) else {}
    league = record.get("league") if isinstance(record.get("league"), dict) else {}
    country = record.get("country") if isinstance(record.get("country"), dict) else {}
    actual = {"id": league.get("id") if type(league.get("id")) is int else None,
              "name": safe_text(league.get("name"), api_key), "country": safe_text(country.get("name"), api_key),
              "type": safe_text(league.get("type"), api_key)}
    issues = []
    if actual["id"] != provider_id:
        issues.append("Returned provider ID differs from the requested candidate ID.")
    for field in ("name", "country", "type"):
        if actual[field] is None or normalize_name(actual[field]) != normalize_name(expected[field]):
            issues.append("Returned " + field + " does not match the candidate expectation.")
    identity_status = "VERIFIED" if not issues else "REVIEW REQUIRED"
    if not reviewed_men_evidence(men_evidence, provider_id):
        issues.append("Men's senior " + expected["teamKind"] + " classification requires independent reviewed evidence; the name is not proof.")
    seasons = record.get("seasons")
    summaries = []
    for year in expected["seasons"]:
        candidates = [s for s in seasons if isinstance(s, dict) and type(s.get("year")) is int and s["year"] == year] if isinstance(seasons, list) else []
        summary = {"season": year, "listed": len(candidates) == 1, "start": None, "end": None,
                   "coverage": {}, "seasonAccess": "UNKNOWN", "issues": []}
        if len(candidates) != 1:
            summary["issues"].append("Requested season is absent or duplicated; endpoint access remains unknown.")
        else:
            season = candidates[0]
            parsed = {}
            for key in ("start", "end"):
                try:
                    value = parse_date(season.get(key), "Season " + key)
                    parsed[key] = value
                    summary[key] = None if value is None else value.isoformat()
                    if value is None:
                        summary["issues"].append(key + " date is unavailable.")
                    elif value > today:
                        summary["issues"].append(key + " date is an unconfirmed future provider schedule.")
                except ValidationError:
                    summary["issues"].append(key + " date is invalid.")
            start, end = parsed.get("start"), parsed.get("end")
            if start is not None and end is not None:
                if end < start:
                    summary["issues"].append("Season end date precedes its start date.")
                elif (end - start).days > MAX_SEASON_SPAN_DAYS:
                    summary["issues"].append("Unusual season duration requires review.")
            coverage = season.get("coverage")
            if isinstance(coverage, dict):
                for key in ("standings", "players", "injuries", "predictions", "odds"):
                    summary["coverage"][key] = coverage.get(key) if type(coverage.get(key)) is bool else None
                fixtures = coverage.get("fixtures")
                fixtures = fixtures if isinstance(fixtures, dict) else {}
                summary["coverage"]["fixtures"] = {key: fixtures.get(key) if type(fixtures.get(key)) is bool else None
                    for key in ("events", "lineups", "statistics_fixtures", "statistics_players")}
            else:
                summary["issues"].append("Coverage information is unavailable.")
        summaries.append(summary)
    return {"provider": "API-Football", "providerId": provider_id, "identity": actual,
            "identityStatus": identity_status, "scopeStatus": "VERIFIED" if not issues else "REVIEW REQUIRED",
            "teamKind": expected["teamKind"], "seasons": summaries, "issues": issues,
            "mappingSaved": False, "storagePermission": "UNCONFIRMED"}

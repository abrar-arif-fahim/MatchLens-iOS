"""Scoped, in-memory football services. No persistence, scheduler or Firebase calls."""

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from convert_api_football_fixture import ReviewRequired, validate_team_mapping
from football_scope import scope_entry, reviewed_men_evidence
from football_provider import ProviderError
from match_event_service import make_related_id, validate_event, index_players
from match_service import prepare_fixture, index_teams, prepare_matches
from validate_competition_schema import validate_catalog
from validate_match_schema import ValidationError, require_text, validate_match


def utc_now():
    return datetime.now(timezone.utc)


def utc_text(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError("An aware UTC clock is required.")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def mapped_team(mapping, identifier):
    if type(identifier) is not int or identifier <= 0:
        raise ReviewRequired("Provider team ID must be a positive integer.")
    return mapping.get(identifier)


def checked_review(review, provider_id, kind):
    # A provider name alone does not establish men's senior competition identity.
    if not reviewed_men_evidence(review, provider_id) or review["teamKind"] != kind:
        raise ReviewRequired("Independent men's senior competition review is required.")


def response_rows(envelope):
    if (not isinstance(envelope, dict) or not isinstance(envelope.get("response"), list)
            or envelope.get("errors") not in ({}, [])
            or type(envelope.get("results")) is not int
            or envelope["results"] != len(envelope["response"])):
        raise ReviewRequired("Incomplete provider response; no partial success claimed.")
    paging = envelope.get("paging")
    if (not isinstance(paging, dict) or type(paging.get("current")) is not int
            or type(paging.get("total")) is not int
            or paging["current"] != 1 or paging["total"] != 1):
        raise ReviewRequired("This fixture/detail response is incomplete or unexpectedly paginated.")
    return envelope["response"]


class FootballDataService:
    """One shared quota client, existing converter and reviewed identity registries.

    scope_reviews and team_kinds are reviewed references, not name-based guesses.
    All optional data stays in memory. A missing mapping is a review result.
    """

    def __init__(self, client, team_mapping, teams, catalog, *, scope_reviews, team_kinds, players=(), player_mapping=None):
        validate_team_mapping(team_mapping)
        index_teams(teams)
        validate_catalog(catalog)
        if not isinstance(scope_reviews, dict) or not isinstance(team_kinds, dict):
            raise ValidationError("Reviewed scope and team-kind registries must be dictionaries.")
        self.client = client
        self.team_mapping = copy.deepcopy(team_mapping)
        self.teams = copy.deepcopy(teams)
        self.catalog = copy.deepcopy(catalog)
        self.reviews = copy.deepcopy(scope_reviews)
        self.team_kinds = copy.deepcopy(team_kinds)
        self.players = index_players(list(players)) if players else {}
        self.player_mapping = copy.deepcopy(player_mapping or {})
        if not isinstance(self.player_mapping, dict) or any(
                type(key) is not int or key <= 0 or value not in self.players
                for key, value in self.player_mapping.items()):
            raise ValidationError("Player mappings require positive provider IDs and validated CC0 player records.")

    def selected(self, provider_id, season=None, *, live=False):
        spec = scope_entry(provider_id, season, live=live)
        checked_review(self.reviews.get(provider_id), provider_id, spec["teamKind"])
        return spec

    def convert(self, record, provider_id=None, season=None):
        league = record.get("league") if isinstance(record, dict) else None
        if not isinstance(league, dict):
            raise ReviewRequired("Fixture league identity is missing.")
        actual_id, actual_season = league.get("id"), league.get("season")
        spec = self.selected(actual_id, actual_season)
        if ((provider_id is not None and actual_id != provider_id)
                or (season is not None and actual_season != season)):
            raise ReviewRequired("Fixture does not belong to the requested competition/edition.")
        item = prepare_fixture(record, self.team_mapping, self.teams, self.catalog, is_demo=False)
        match = item["match"]
        for field in ("homeTeamId", "awayTeamId"):
            if self.team_kinds.get(match[field]) != spec["teamKind"]:
                raise ReviewRequired("Club/national team classification is absent or inconsistent.")
        # Both selected World Cup editions are historical in this application.
        if actual_id == 1 and match["status"] in {"scheduled", "live"}:
            raise ReviewRequired("World Cup 2022/2026 cannot be presented as upcoming/live in this historical browser.")
        return match

    def convert_rows(self, rows, provider_id=None, season=None):
        matches, issues, seen = [], [], set()
        for row in rows:
            try:
                match = self.convert(row, provider_id, season)
                if match["matchId"] in seen:
                    raise ReviewRequired("Duplicate fixture ID in response.")
                seen.add(match["matchId"])
                matches.append(match)
            except ValidationError as error:
                issues.append(str(error))
            except (TypeError, KeyError, ValueError):
                issues.append("REVIEW REQUIRED: Malformed fixture; raw response withheld.")
        return {"matches": matches, "issues": issues, "returned": len(rows)}

    def fixtures(self, provider_id, season, mode="history"):
        self.selected(provider_id, season, live=mode == "live")
        if mode not in {"history", "upcoming", "all", "live"}:
            raise ValidationError("Unknown fixture selection mode.")
        if provider_id == 1 and mode not in {"history", "all"}:
            raise ReviewRequired("Selected World Cup editions support historical browsing only.")
        parameters = {"league": provider_id, "season": season, "timezone": "UTC"}
        if mode == "live":
            parameters["live"] = str(provider_id)
        rows = response_rows(self.client.get("/fixtures", parameters))
        result = self.convert_rows(rows, provider_id, season)
        statuses = {"history": {"finished", "cancelled", "postponed"},
                    "upcoming": {"scheduled", "postponed"}, "live": {"live"}}
        if mode in statuses:
            result["matches"] = [match for match in result["matches"] if match["status"] in statuses[mode]]
        return result

    def checked_match(self, match):
        validate_match(match)
        if (match["isDemo"] is not False or match["source"] != "API-Football"
                or not isinstance(match["sourceCompetitionId"], str)
                or not re.fullmatch(r"[1-9][0-9]*", match["sourceCompetitionId"])
                or not re.fullmatch(r"[1-9][0-9]*", match["sourceMatchId"])
                or not re.fullmatch(r"[0-9]{4}", match["season"])
                or match["matchId"] != "match_api_football_fixture_" + match["sourceMatchId"]):
            raise ReviewRequired("Details require an already validated real-source provider match.")
        spec = self.selected(int(match["sourceCompetitionId"]), int(match["season"]))
        if int(match["sourceCompetitionId"]) == 1 and match["status"] in {"scheduled", "live"}:
            raise ReviewRequired("Historical World Cup matches cannot be requested as upcoming/live details.")
        prepare_matches([match], self.teams, self.catalog)
        for field in ("homeTeamId", "awayTeamId"):
            if match[field] not in self.team_mapping.values() or self.team_kinds.get(match[field]) != spec["teamKind"]:
                raise ReviewRequired("Detail match team has no verified provider mapping.")

    def live_snapshot(self, tracked_ids=()):
        # One request handles the five leagues. Reconcile tracked IDs on alternate
        # ticks so a fixture leaving the live list can still receive its FT result.
        leagues = [number for number in (39, 140, 78, 135, 61) if number in self.reviews]
        if not leagues:
            raise ReviewRequired("No reviewed active leagues are configured.")
        for number in leagues:
            self.selected(number, 2026, live=True)
        parameters = {"timezone": "UTC"}
        if tracked_ids:
            if len(tracked_ids) > 20 or any(type(value) is not int or value <= 0 for value in tracked_ids):
                raise ValidationError("Reconciliation accepts at most 20 positive fixture IDs per call.")
            parameters["ids"] = "-".join(str(value) for value in sorted(set(tracked_ids)))
        else:
            parameters["live"] = "-".join(map(str, leagues))
        rows = response_rows(self.client.get("/fixtures", parameters))
        result = self.convert_rows(rows)
        accepted = []
        for match in result["matches"]:
            if (int(match["sourceCompetitionId"]) not in leagues
                    or tracked_ids and int(match["sourceMatchId"]) not in tracked_ids):
                result["issues"].append("REVIEW REQUIRED: Response fixture is outside the live query's leagues/IDs.")
            else:
                accepted.append(match)
        result["matches"] = accepted
        result["events"] = []
        result["eventSnapshots"] = []
        converted = {row["sourceMatchId"]: row for row in result["matches"]}
        if tracked_ids and any(str(identifier) not in converted for identifier in tracked_ids):
            result["issues"].append("REVIEW REQUIRED: A tracked fixture was absent; its final status was not guessed.")
        for row in rows:
            fixture = row.get("fixture") if isinstance(row, dict) else None
            match = converted.get(str(fixture.get("id"))) if isinstance(fixture, dict) else None
            if match is not None and isinstance(row.get("events"), list):
                result["eventSnapshots"].append(match["matchId"])
                projected = convert_events(row["events"], match, self.team_mapping, self.player_mapping, self.players)
                result["events"].extend(projected["events"])
                result["issues"].extend(projected["issues"])
        return result

    def events(self, match, player_mapping=None):
        self.checked_match(match)
        mapping = self.player_mapping if player_mapping is None else player_mapping
        if not isinstance(mapping, dict) or any(type(key) is not int or key <= 0 or value not in self.players
                                               for key, value in mapping.items()):
            raise ValidationError("Event mappings require positive provider IDs and verified player records.")
        rows = response_rows(self.client.get("/fixtures/events", {"fixture": int(match["sourceMatchId"])}))
        return convert_events(rows, match, self.team_mapping, mapping, self.players)

    def details(self, match, kind):
        self.checked_match(match)
        endpoints = {"lineups": "/fixtures/lineups", "statistics": "/fixtures/statistics"}
        if kind not in endpoints:
            raise ValidationError("Choose lineups or statistics explicitly; no automatic detail fan-out.")
        rows = response_rows(self.client.get(endpoints[kind], {"fixture": int(match["sourceMatchId"])}))
        return project_team_details(rows, match, self.team_mapping, kind)

    def standings(self, provider_id, season):
        spec = self.selected(provider_id, season)
        rows = response_rows(self.client.get("/standings", {"league": provider_id, "season": season}))
        result = project_standings(rows, provider_id, season, self.team_mapping)
        accepted = []
        for row in result["rows"]:
            if self.team_kinds.get(row["teamId"]) != spec["teamKind"]:
                result["issues"].append("REVIEW REQUIRED: Standings club/national classification mismatch.")
            else:
                accepted.append(row)
        result.update(rows=accepted, available=bool(accepted), source="API-Football", providerCompetitionId=provider_id, season=season)
        return result


def convert_events(rows, match, team_mapping, player_mapping, players):
    """Stable event keys for repeated full snapshots. Scores are never derived."""
    events, issues, seen = [], [], set()
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise ReviewRequired("Event is not an object.")
            team = mapped_team(team_mapping, (row.get("team") or {}).get("id"))
            if team not in (match["homeTeamId"], match["awayTeamId"]):
                raise ReviewRequired("Event has an unknown/nonparticipating team.")
            provider_player = (row.get("player") or {}).get("id")
            if provider_player is not None and (type(provider_player) is not int or provider_player <= 0):
                raise ReviewRequired("Invalid event player identifier.")
            player = player_mapping.get(provider_player) if provider_player is not None else None
            if player is not None and player not in players:
                raise ReviewRequired("Event player mapping has no validated CC0 player record.")
            if provider_player is not None and player is None:
                issues.append("REVIEW REQUIRED: Unmapped event player remains null; no identity guessed.")
            detail, kind = row.get("detail"), row.get("type")
            require_text(detail, "Event detail")
            require_text(kind, "Event type")
            event_type = {"Goal": "goal", "subst": "substitution"}.get(kind, "other")
            if kind == "Card":
                event_type = {"Yellow Card": "yellowCard", "Red Card": "redCard", "Second Yellow card": "redCard"}.get(detail, "other")
            clock = row.get("time") or {}
            identity = {"team": team, "providerPlayer": provider_player,
                        "assist": (row.get("assist") or {}).get("id"), "type": kind,
                        "detail": detail, "minute": clock.get("elapsed"), "added": clock.get("extra")}
            key = digest(identity)
            if key in seen:
                issues.append("REVIEW REQUIRED: Indistinguishable duplicate event withheld; no duplicate emitted.")
                continue
            seen.add(key)
            event = {"eventId": make_related_id(match["matchId"], "event", "provider_" + key[:32]),
                     "matchId": match["matchId"], "teamId": team, "playerId": player,
                     "eventType": event_type, "matchMinute": clock.get("elapsed"), "addedTime": clock.get("extra"),
                     "label": detail, "isDemo": False, "source": "API-Football"}
            validate_event(event, match, players)
            events.append(event)
        except ValidationError as error:
            issues.append(str(error))
        except (TypeError, AttributeError, ValueError):
            issues.append("REVIEW REQUIRED: Malformed event; raw response withheld.")
    return {"events": events, "issues": issues, "complete": not issues}


def project_team_details(rows, match, team_mapping, kind):
    """Optional statistics/lineups DTO, deliberately separate from match documents."""
    output, issues, seen = [], [], set()
    for row in rows:
        try:
            team_id = mapped_team(team_mapping, (row.get("team") or {}).get("id"))
            if team_id not in (match["homeTeamId"], match["awayTeamId"]) or team_id in seen:
                raise ReviewRequired("Unknown or duplicate detail team.")
            seen.add(team_id)
            result = {"teamId": team_id, "source": "API-Football"}
            if kind == "statistics":
                values = row.get("statistics")
                if not isinstance(values, list):
                    raise ReviewRequired("Statistics are unavailable, not zero.")
                selected, names = [], set()
                for item in values:
                    label, value = item.get("type"), item.get("value")
                    require_text(label, "Statistic name")
                    if label in names or (value is not None and type(value) not in (int, float, str)):
                        raise ReviewRequired("Duplicate/invalid statistic; not invented.")
                    names.add(label)
                    if isinstance(value, str):
                        require_text(value, "Statistic value")
                    digest(value)  # Reject NaN/infinity before a downstream consumer.
                    selected.append({"name": label, "value": value})
                result["statistics"] = selected
            else:
                formation = row.get("formation")
                if formation is not None:
                    require_text(formation, "Formation")
                result["formation"] = formation
                lineup_ids = set()
                for key in ("startXI", "substitutes"):
                    lineup = row.get(key)
                    if lineup is None:
                        result[key] = None
                        continue
                    if not isinstance(lineup, list):
                        raise ReviewRequired("Invalid lineup list.")
                    result[key] = []
                    for entry in lineup:
                        player = entry.get("player") or {}
                        identifier = player.get("id")
                        if type(identifier) is not int or identifier <= 0:
                            raise ReviewRequired("Lineup player ID unavailable.")
                        if identifier in lineup_ids:
                            raise ReviewRequired("Duplicate lineup player ID.")
                        lineup_ids.add(identifier)
                        # Provider association is not a verified Wikidata mapping.
                        result[key].append({"providerPlayerId": identifier, "playerId": None})
            output.append(result)
        except (ValidationError, TypeError, AttributeError, ValueError):
            issues.append("REVIEW REQUIRED: Invalid or missing optional team detail.")
    if len(seen) != 2:
        issues.append("Optional data is unavailable for one or both participants.")
    return {"teams": output, "issues": issues, "available": bool(output)}


def project_standings(rows, provider_id, season, team_mapping):
    output, issues, seen = [], [], set()
    for record in rows:
        try:
            league = record["league"]
            if (type(league["id"]) is not int or league["id"] != provider_id
                    or type(league["season"]) is not int or league["season"] != season):
                raise ReviewRequired("Standings competition/edition mismatch.")
            groups = league["standings"]
            if not isinstance(groups, list):
                raise ReviewRequired("Standings are unavailable.")
            for group in groups:
                if not isinstance(group, list):
                    raise ReviewRequired("Standings group is not an array.")
                for row in group:
                    identifier = mapped_team(team_mapping, row["team"]["id"])
                    if identifier is None or identifier in seen:
                        raise ReviewRequired("Standings contain unmapped/duplicate participants.")
                    rank, points = row.get("rank"), row.get("points")
                    if (rank is not None and (type(rank) is not int or rank <= 0)
                            or points is not None and type(points) is not int):
                        raise ReviewRequired("Invalid standings rank/points.")
                    seen.add(identifier)
                    output.append({"teamId": identifier, "rank": rank, "points": points,
                                   "group": row.get("group") if isinstance(row.get("group"), str) else None})
        except (ValidationError, KeyError, TypeError, AttributeError):
            issues.append("REVIEW REQUIRED: Standings incomplete or identity mapping unavailable.")
    return {"rows": output, "issues": issues, "available": bool(output)}


class LiveMatchEngine:
    """One tick per caller invocation, never an autonomous loop or background job."""

    def __init__(self, service, *, clock=utc_now, interval_seconds=60, idle_seconds=900):
        if type(interval_seconds) is not int or interval_seconds < 60 or type(idle_seconds) is not int or idle_seconds < interval_seconds:
            raise ValidationError("Live intervals must be >=60 seconds; idle polling must be slower.")
        self.service, self.clock = service, clock
        self.interval, self.idle = interval_seconds, idle_seconds
        self.matches, self.events, self.last_success, self.next_refresh = {}, {}, None, None
        self._reconcile = False
        self._cursor = 0

    def tick(self):
        now = self.clock()
        utc_text(now)
        now = now.astimezone(timezone.utc)
        if self.next_refresh is not None and now < self.next_refresh:
            return {"status": "WAIT", "changes": [], "lastSuccessfulRefreshUtc": self.last_success,
                    "nextRefreshUtc": utc_text(self.next_refresh)}
        tracked = sorted(int(row["sourceMatchId"]) for row in self.matches.values() if row["status"] == "live")
        # Rotate reconciliation in blocks of 20; no automatic pagination/fan-out.
        selected = []
        if self._reconcile and tracked:
            self._cursor %= len(tracked)
            selected = (tracked + tracked)[self._cursor:self._cursor + min(20, len(tracked))]
            self._cursor = (self._cursor + len(selected)) % len(tracked)
        # A missing old fixture must not starve discovery of new live fixtures.
        self._reconcile = not self._reconcile
        try:
            batch = self.service.live_snapshot(selected)
        except (ValidationError, ProviderError, OSError):
            self.next_refresh = now + timedelta(seconds=self.idle)
            return {"status": "ERROR", "changes": [], "lastSuccessfulRefreshUtc": self.last_success,
                    "nextRefreshUtc": utc_text(self.next_refresh), "issues": ["Refresh failed; retained data is stale, not current."]}
        for match in batch["matches"]:
            previous = self.matches.get(match["matchId"])
            if previous is not None and previous["status"] in {"finished", "cancelled"} and match["status"] in {"live", "scheduled"}:
                batch["issues"].append("REVIEW REQUIRED: Terminal match status regressed; stale data was withheld.")
        for match_id in batch.get("eventSnapshots", []):
            old_ids = {key for key, event in self.events.items() if event["matchId"] == match_id}
            new_ids = {event["eventId"] for event in batch.get("events", []) if event["matchId"] == match_id}
            if old_ids - new_ids:
                batch["issues"].append("REVIEW REQUIRED: Event removal/correction or incomplete snapshot needs review; no duplicate replacement emitted.")
        if batch["issues"]:
            self.next_refresh = now + timedelta(seconds=self.idle)
            return {"status": "REVIEW REQUIRED", "changes": [], "eventChanges": [],
                    "issues": batch["issues"], "lastSuccessfulRefreshUtc": self.last_success,
                    "nextRefreshUtc": utc_text(self.next_refresh)}
        changes = []
        for match in batch["matches"]:
            previous = self.matches.get(match["matchId"])
            if previous != match:
                changes.append({"operation": "CREATE" if previous is None else "UPDATE", "match": copy.deepcopy(match)})
                self.matches[match["matchId"]] = copy.deepcopy(match)
        event_changes = []
        for event in batch.get("events", []):
            if self.events.get(event["eventId"]) != event:
                event_changes.append(copy.deepcopy(event))
                self.events[event["eventId"]] = copy.deepcopy(event)
        if not batch["issues"]:
            self.last_success = utc_text(now)
        active = any(row["status"] == "live" for row in self.matches.values())
        delay = self.interval if active else self.idle
        remaining = self.service.client.budget.remaining
        if callable(remaining):
            remaining = remaining()
        if isinstance(remaining, dict):
            left = remaining.get("daily", remaining.get("dailyRemaining"))
            if type(left) is int and left > 0:
                seconds_left = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1) - now).total_seconds()
                delay = max(delay, int(seconds_left / left) + 1)
        self.next_refresh = now + timedelta(seconds=delay)
        return {"status": "REVIEW REQUIRED" if batch["issues"] else "OK", "changes": changes,
                "eventChanges": event_changes,
                "lastSuccessfulRefreshUtc": self.last_success, "nextRefreshUtc": utc_text(self.next_refresh),
                "issues": batch["issues"], "activeTracked": sum(row["status"] == "live" for row in self.matches.values())}

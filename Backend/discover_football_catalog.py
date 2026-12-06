"""Bounded Wikidata CC0 catalog discovery; never import into Firestore.

Competition/edition Q-IDs must be independently reviewed before traversal. Search
is candidate inspection only. Exact identity fields stay separate from qualified
competition/roster relationships; unqualified statements do not prove a season.
"""

import argparse
import copy
import json
import re
import time
from datetime import date, datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from discover_team_ids import english_aliases, english_description, other_section, statement_ids
from football_identity_sync import fingerprint, prepare_wikidata_identity
from prepare_multiple_players import birth_date, english_label, normalize_name, save_json_atomic, valid_id
from validate_match_schema import ValidationError, reject_duplicate_fields, require_text


USER_AGENT = "MatchLensUniversityProject/1.0 (bounded CC0 identity catalog research)"
SCOPES = {
    "premierLeague": ("Premier League", "England", "club"),
    "laLiga": ("La Liga", "Spain", "club"),
    "bundesliga": ("Bundesliga", "Germany", "club"),
    "serieA": ("Serie A", "Italy", "club"),
    "ligue1": ("Ligue 1", "France", "club"),
    "worldCup2022": ("2022 FIFA World Cup", None, "national"),
    "worldCup2026": ("2026 FIFA World Cup", None, "national"),
}
ENTITY_PREFIX = "http://www.wikidata.org/entity/"


class CatalogStopped(ValidationError):
    """Transient/budget failure: never acknowledge this page as processed."""


class CatalogClient:
    """Paced requests with a hard budget, bounded bodies and no implicit retry."""

    def __init__(self, max_requests=20, *, opener=None, pause=None, interval=1.0):
        if type(max_requests) is not int or not 1 <= max_requests <= 400:
            raise ValidationError("Wikidata request budget must be 1–400.")
        self.max_requests, self.requests_used = max_requests, 0
        self.opener, self.pause = opener or urlopen, pause or time.sleep
        self.interval, self.entities, self.stopped = interval, {}, False

    def _json(self, url):
        if self.stopped or self.requests_used >= self.max_requests:
            raise CatalogStopped("Wikidata request budget exhausted or access paused; no retry made.")
        if self.requests_used and self.interval:
            self.pause(self.interval)
        self.requests_used += 1
        try:
            request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with self.opener(request, timeout=30) as response:
                body = response.read(8 * 1024 * 1024 + 1)
                if len(body) > 8 * 1024 * 1024:
                    raise ValidationError("Wikidata response exceeded the in-memory limit.")
                value = json.loads(body, object_pairs_hook=reject_duplicate_fields)
                if not isinstance(value, dict) or "error" in value:
                    self.stopped = True
                    error = value.get("error") if isinstance(value, dict) else None
                    code = error.get("code") if isinstance(error, dict) else None
                    code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}", code) else "invalid-response"
                    raise CatalogStopped("Wikidata API error " + code + "; stopped without retry.")
                return value
        except HTTPError as error:
            self.stopped = True
            code = error.code
            error.close()
            raise CatalogStopped(f"Wikidata HTTP {code}; stopped without retry.") from None
        except (URLError, OSError, HTTPException):
            self.stopped = True
            raise CatalogStopped("Wikidata request failed; stopped without retry.") from None
        except (ValueError, UnicodeError) as error:
            if isinstance(error, ValidationError):
                raise
            self.stopped = True
            raise CatalogStopped("Wikidata returned invalid JSON.") from None

    def get_entity(self, identifier):
        if not valid_id(identifier):
            raise ValidationError("A canonical Wikidata Q-ID is required.")
        if identifier not in self.entities:
            data = self._json(f"https://www.wikidata.org/wiki/Special:EntityData/{identifier}.json")
            entities = data.get("entities")
            entity = entities.get(identifier) if isinstance(entities, dict) else None
            if not isinstance(entity, dict) or entity.get("id") != identifier or "missing" in entity or entity.get("redirect"):
                raise ValidationError("Wikidata entity is missing, redirected or inconsistent; review manually.")
            self.entities[identifier] = entity
        return self.entities[identifier]

    def search_competition(self, name):
        require_text(name, "Expected competition name")
        data = self._json("https://www.wikidata.org/w/api.php?" + urlencode({
            "action": "wbsearchentities", "language": "en", "type": "item", "format": "json", "search": name, "limit": 5,
        }))
        rows = data.get("search")
        if not isinstance(rows, list):
            raise ValidationError("Wikidata search result is incomplete.")
        # Candidate order is never an identity approval.
        return [{"wikidataId": row["id"], "label": row.get("label"), "status": "REVIEW REQUIRED"}
                for row in rows if isinstance(row, dict) and valid_id(row.get("id"))]

    def get_entities(self, identifiers):
        """Official batch lookup, sharing the same cache and request budget."""
        if (not isinstance(identifiers, list) or len(identifiers) > 40
                or any(not valid_id(value) for value in identifiers)):
            raise ValidationError("Batch entity requests accept at most 40 canonical Q-IDs.")
        missing = sorted(key for key in set(identifiers) if key not in self.entities
                         or not any(self.entities[key].get("labels", {}).get(lang) for lang in ("en", "mul")))
        if missing:
            data = self._json("https://www.wikidata.org/w/api.php?" + urlencode({
                "action": "wbgetentities", "ids": "|".join(missing), "languages": "en|mul",
                "props": "labels|descriptions|aliases|claims", "format": "json"}))
            rows = data.get("entities")
            if not isinstance(rows, dict):
                raise ValidationError("Batch entity response is incomplete.")
            for identifier in missing:
                entity = rows.get(identifier)
                if isinstance(entity, dict) and entity.get("id") == identifier and "missing" not in entity and not entity.get("redirect"):
                    self.entities[identifier] = entity
        return {key: self.entities[key] for key in identifiers if key in self.entities}

    def get_entities_by_titles(self, titles):
        """Resolve candidate article titles through Wikidata, never guess Q-IDs.

        This returns structured CC0 entities, not Wikipedia page text. Callers
        still verify names, country, classification and relationships separately.
        """
        if not isinstance(titles, list) or not 1 <= len(titles) <= 40:
            raise ValidationError("Provide 1 to 40 candidate titles per request.")
        for title in titles:
            require_text(title, "Candidate title")
            if "|" in title: raise ValidationError("Candidate title cannot contain an API separator.")
        data = self._json("https://www.wikidata.org/w/api.php?" + urlencode({
            "action": "wbgetentities", "sites": "enwiki", "titles": "|".join(titles),
            "languages": "en|mul", "props": "labels|descriptions|aliases|claims", "format": "json"}))
        rows = data.get("entities")
        if not isinstance(rows, dict): raise ValidationError("Title lookup returned an incomplete entity response.")
        for row in rows.values():
            if isinstance(row, dict) and valid_id(row.get("id")) and "missing" not in row and not row.get("redirect"):
                self.entities[row["id"]] = row
        return [row["id"] for row in rows.values() if isinstance(row, dict) and row.get("id") in self.entities]

    def query(self, query):
        data = self._json("https://query.wikidata.org/sparql?" + urlencode({"query": query, "format": "json"}))
        results = data.get("results")
        rows = results.get("bindings") if isinstance(results, dict) else None
        if not isinstance(rows, list):
            raise ValidationError("Wikidata query results are incomplete.")
        return rows


def checked_reference(reference):
    if not isinstance(reference, dict) or not isinstance(reference.get("scope"), str) or reference["scope"] not in SCOPES:
        raise ValidationError("Choose one reviewed Big Five league or World Cup edition scope.")
    if not valid_id(reference.get("competitionWikidataId")):
        raise ValidationError("Discover/review a competition Q-ID first; IDs are never guessed.")
    if reference.get("gender") != "men" or reference.get("level") != "senior":
        raise ValidationError("Independent men's senior competition classification evidence is required.")
    require_text(reference.get("evidence"), "Reviewed competition evidence")
    require_text(reference.get("expectedCompetitionName"), "Reviewed competition name")
    if normalize_name(reference["expectedCompetitionName"]) != normalize_name(SCOPES[reference["scope"]][0]):
        raise ValidationError("Reviewed competition name must identify the selected scope, not a different league or edition.")
    return SCOPES[reference["scope"]]


def verify_competition(client, reference):
    checked_reference(reference)
    entity = client.get_entity(reference["competitionWikidataId"])
    names = [english_label(entity)] + english_aliases(entity)
    if not any(normalize_name(value) == normalize_name(reference["expectedCompetitionName"]) for value in names):
        raise ValidationError("Competition English label/aliases disagree with the reviewed identity.")
    if other_section(english_label(entity)) or other_section(english_description(entity), description=True):
        raise ValidationError("Excluded competition section; identity review required.")
    expected_country = SCOPES[reference["scope"]][1]
    countries = statement_ids(entity, "P17")
    if expected_country is not None and countries:
        labels = {normalize_name(english_label(client.get_entity(value))) for value in countries}
        if normalize_name(expected_country) not in labels:
            # A sovereign UK statement is compatible with an independently
            # reviewed English league, but is not itself proof of England.
            description = normalize_name(english_description(entity)).split()
            english_league = expected_country == "England" and labels == {"united kingdom"} and bool({"england", "english"}.intersection(description))
            if not english_league:
                raise ValidationError("Competition country does not match the requested first-division scope.")
    pending = statement_ids(entity, "P31", classification=True)
    seen, classified = set(), False
    acceptable = {"association football league", "football league", "association football competition",
                  "association football tournament", "edition of the fifa world cup", "fifa world cup"}
    for _ in range(4):
        parents = set()
        for identifier in pending:
            if identifier in seen:
                continue
            if len(seen) >= 20:
                raise ValidationError("Competition classification lookup budget exceeded.")
            seen.add(identifier)
            category = client.get_entity(identifier)
            if normalize_name(english_label(category)) in acceptable:
                classified = True
                break
            parents.update(statement_ids(category, "P279", classification=True))
        if classified:
            break
        pending = sorted(parents)
    if not classified:
        raise ValidationError("Competition association-football classification is missing or uncertain.")
    if reference["scope"].startswith("worldCup"):
        year = reference["scope"][-4:]
        if not any(year in normalize_name(name).split() for name in names):
            raise ValidationError("World Cup reference must identify the selected edition, not the general tournament.")
    return entity


def query_page(client, reference, *, kind="teams", team_id=None, cursor=None, limit=20):
    """One query page. The caller acknowledges processed records before resuming.

    Returned Q-IDs are candidates. Entity validators must still establish identity
    and qualified relationship evidence; query membership alone is not approval.
    """
    _, _, team_kind = checked_reference(reference)
    if kind not in {"teams", "players"} or type(limit) is not int or not 1 <= limit <= 100:
        raise ValidationError("Choose teams/players and a page size between 1 and 100.")
    if cursor is not None and not valid_id(cursor):
        raise ValidationError("The query cursor must be a canonical Q-ID.")
    competition = reference["competitionWikidataId"]
    if kind == "players":
        if not valid_id(team_id):
            raise ValidationError("Player discovery requires an explicitly validated team Q-ID.")
        prepare_candidate(client, team_id, reference, kind="teams")
        pattern = f"?item p:P54 ?statement . ?statement ps:P54 wd:{team_id} ."
    elif team_kind == "national":
        # An edition already lists its participants. Reuse those exact claims
        # instead of sending a redundant SPARQL request.
        identifiers = sorted(value for value in statement_ids(client.get_entity(competition), "P1923", classification=True)
                             if cursor is None or value > cursor)
        return {"ids": identifiers[:limit], "hasMore": len(identifiers) > limit,
                "nextCursor": identifiers[limit - 1] if len(identifiers) > limit else None,
                "queryFingerprint": fingerprint({"scope": reference, "kind": kind, "teamId": team_id}),
                "source": "Wikidata", "license": "CC0-1.0"}
    else:
        # The existing validator's reviewed football-club class excludes many
        # similarly linked leagues/organizations before spending entity requests.
        # Candidates still need the full identity and season checks below.
        pattern = (f"?item p:P118 ?statement . ?statement ps:P118 wd:{competition} . "
                   "?item <http://www.wikidata.org/prop/direct/P31>/<http://www.wikidata.org/prop/direct/P279>* wd:Q476028 . "
                   "FILTER EXISTS { ?item <http://www.wikidata.org/prop/direct/P17> ?country }")
    after = f'FILTER(STR(?item) > "{ENTITY_PREFIX}{cursor}")' if cursor else ""
    query = f"""PREFIX wd: <http://www.wikidata.org/entity/>
    PREFIX p: <http://www.wikidata.org/prop/>
    PREFIX ps: <http://www.wikidata.org/prop/statement/>
    PREFIX wikibase: <http://wikiba.se/ontology#>
    SELECT DISTINCT ?item WHERE {{
      {pattern}
      FILTER NOT EXISTS {{ ?statement wikibase:rank wikibase:DeprecatedRank }}
      {after}
    }} ORDER BY STR(?item) LIMIT {limit + 1}"""
    rows = client.query(query)
    identifiers = []
    for row in rows:
        value = row.get("item", {}).get("value") if isinstance(row, dict) else None
        identifier = value.removeprefix(ENTITY_PREFIX) if isinstance(value, str) and value.startswith(ENTITY_PREFIX) else None
        if not valid_id(identifier) or (cursor is not None and identifier <= cursor):
            raise ValidationError("Unexpected or non-advancing Wikidata query identity.")
        identifiers.append(identifier)
    if identifiers != sorted(set(identifiers)) or len(identifiers) > limit + 1:
        raise ValidationError("Duplicate/unordered/oversized query page; cursor not advanced.")
    return {"ids": identifiers[:limit], "hasMore": len(identifiers) > limit,
            "nextCursor": identifiers[limit - 1] if len(identifiers) > limit else None,
            "queryFingerprint": fingerprint({"scope": reference, "kind": kind, "teamId": team_id}),
            "source": "Wikidata", "license": "CC0-1.0"}


def relationship(entity, property_id, target_id, reference):
    """Qualifiers demonstrate overlap only, never a current/full-season roster."""
    expected_start, expected_end = reference.get("startDate"), reference.get("endDate")
    try:
        if not isinstance(expected_start, str) or not isinstance(expected_end, str):
            raise ValueError
        selected_start, selected_end = date.fromisoformat(expected_start), date.fromisoformat(expected_end)
        if selected_end < selected_start:
            raise ValueError
    except ValueError:
        selected_start = selected_end = None
    candidates = []
    claims = entity.get("claims", {})
    statements = claims.get(property_id, []) if isinstance(claims, dict) else []
    if not isinstance(statements, list):
        raise ValidationError("Relationship statements are invalid.")
    for statement in statements:
        if not isinstance(statement, dict) or statement.get("rank") == "deprecated":
            continue
        snak = statement.get("mainsnak")
        data = snak.get("datavalue") if isinstance(snak, dict) else None
        value = data.get("value", {}) if isinstance(data, dict) else {}
        if not isinstance(value, dict) or value.get("id") != target_id:
            continue
        boundaries = {}
        date_evidence = {}
        qualifiers = statement.get("qualifiers", {})
        for prop, name in (("P580", "startDate"), ("P582", "endDate")):
            snaks = qualifiers.get(prop, []) if isinstance(qualifiers, dict) else []
            date_evidence[name] = []
            for snak in snaks if isinstance(snaks, list) else []:
                data = snak.get("datavalue") if isinstance(snak, dict) else None
                raw = data.get("value", {}) if isinstance(data, dict) else {}
                if isinstance(raw, dict):
                    # Preserve the source's precision (including year-only dates)
                    # without turning an uncertain year into an invented day.
                    date_evidence[name].append({key: raw.get(key) for key in ("time", "precision", "calendarmodel", "before", "after")})
            if not isinstance(snaks, list) or len(snaks) != 1:
                boundaries[name] = None
                continue
            data = snaks[0].get("datavalue") if isinstance(snaks[0], dict) else None
            value = data.get("value", {}) if isinstance(data, dict) else {}
            raw = value.get("time") if isinstance(value, dict) else None
            try:
                if (not isinstance(raw, str) or not re.fullmatch(r"\+[0-9]{4}-[0-9]{2}-[0-9]{2}T00:00:00Z", raw)
                        or value.get("precision") != 11 or value.get("calendarmodel") != "http://www.wikidata.org/entity/Q1985727"
                        or value.get("before", 0) != 0 or value.get("after", 0) != 0):
                    raise ValueError
                boundaries[name] = date.fromisoformat(raw[1:11])
            except ValueError:
                boundaries[name] = None
        start, end = boundaries["startDate"], boundaries["endDate"]
        status = "REVIEW REQUIRED"
        reason = "Unqualified/incomplete dates do not establish the selected season or current affiliation."
        if start is not None and end is not None and selected_start is not None:
            if end < start:
                reason = "Relationship end precedes its start."
            elif start <= selected_end and end >= selected_start:
                status, reason = "VERIFIED", "Qualified statement overlaps the explicitly selected interval only."
            else:
                reason = "Qualified relationship does not overlap the selected interval."
        candidates.append({"subjectId": "wikidata_" + entity["id"], "targetId": "wikidata_" + target_id,
                           "statementId": statement.get("id") if isinstance(statement.get("id"), str) else None,
                           "property": property_id, "startDate": start.isoformat() if start else None,
                           "endDate": end.isoformat() if end else None, "status": status, "reason": reason,
                           "dateEvidence": date_evidence,
                           "source": "Wikidata", "license": "CC0-1.0"})
    return candidates or [{"subjectId": "wikidata_" + entity["id"], "targetId": "wikidata_" + target_id,
                           "property": property_id, "status": "REVIEW REQUIRED", "reason": "Relationship statement missing.",
                           "source": "Wikidata", "license": "CC0-1.0"}]


def prepare_candidate(client, identifier, reference, *, kind="teams", team_id=None):
    _, expected_country, team_kind = checked_reference(reference)
    if kind not in {"teams", "players"} or not valid_id(identifier) or kind == "players" and not valid_id(team_id):
        raise ValidationError("A canonical candidate identity and explicit team/player kind are required.")
    entity = client.get_entity(identifier)
    name = english_label(entity)
    identity_reference = {"wikidataId": identifier, "expectedName": name,
                          "evidence": "Direct Wikidata entity identity and classification statements."}
    if kind == "players":
        # A supplied Q-ID is not proof that this team belongs to the reviewed
        # league/edition. Reuse its cached full validation for direct callers too.
        prepare_candidate(client, team_id, reference, kind="teams")
        # Resolve class labels from statements; do not guess newly introduced IDs.
        for property_id, acceptable in (("P31", {"human"}), ("P21", {"male"}),
                                        ("P106", {"association football player", "football player"})):
            labels = {normalize_name(english_label(client.get_entity(value))) for value in statement_ids(entity, property_id)}
            if not labels.intersection(acceptable) or property_id == "P21" and labels != {"male"}:
                raise ValidationError("REVIEW REQUIRED: male human football-player classification is incomplete.")
        identity_reference["expectedDateOfBirth"] = birth_date(entity)
        record = prepare_wikidata_identity(kind, identity_reference, client.get_entity)
        links = relationship(entity, "P54", team_id, reference)
    else:
        countries = statement_ids(entity, "P17")
        if len(countries) != 1:
            raise ValidationError("Team country is absent or ambiguous.")
        country_id = countries[0]
        country = english_label(client.get_entity(country_id))
        if expected_country is not None and country != expected_country:
            if expected_country == "England" and country == "United Kingdom":
                country_id, country = "Q21", "England"  # Existing separately checked geographic rule.
            else:
                raise ValidationError("Team country differs from the selected league.")
        # Until an application abbreviation is reviewed, use the actual English
        # label as the display shortName; no official abbreviation is invented.
        identity_reference.update(expectedCountry=country, countryWikidataId=country_id,
                                  shortName=name, gender="men", level="senior", teamKind=team_kind)
        record = prepare_wikidata_identity(kind, identity_reference, client.get_entity)
        if team_kind == "national":
            edition = client.get_entity(reference["competitionWikidataId"])
            participants = statement_ids(edition, "P1923", classification=True)
            if identifier not in participants:
                raise ValidationError("National team is not a stated participant in the reviewed edition.")
            links = [{"subjectId": record["teamId"], "targetId": "wikidata_" + edition["id"],
                      "property": "P1923", "status": "VERIFIED", "reason": "Participant in this specific reviewed edition.",
                      "source": "Wikidata", "license": "CC0-1.0"}]
        else:
            if reference["competitionWikidataId"] not in statement_ids(entity, "P118"):
                raise ValidationError("Team has no non-deprecated relationship with the reviewed league.")
            links = relationship(entity, "P118", reference["competitionWikidataId"], reference)
    return record, links


def discover_page(client, reference, *, kind="teams", team_id=None, checkpoint=None, limit=20, on_page=None):
    """Prepare one complete page and acknowledge before advancing a checkpoint."""
    verify_competition(client, reference)
    expected = fingerprint({"scope": reference, "kind": kind, "teamId": team_id})
    cursor, seen = None, set()
    if checkpoint is not None:
        if (not isinstance(checkpoint, dict) or set(checkpoint) != {"queryFingerprint", "cursor", "seenIds", "complete"}
                or checkpoint["queryFingerprint"] != expected or type(checkpoint["complete"]) is not bool
                or not isinstance(checkpoint["seenIds"], list)
                or any(not valid_id(value) for value in checkpoint["seenIds"])
                or len(checkpoint["seenIds"]) != len(set(checkpoint["seenIds"]))
                or len(checkpoint["seenIds"]) > 10000):
            raise ValidationError("Checkpoint is malformed or belongs to a different query.")
        cursor, seen = checkpoint["cursor"], set(checkpoint["seenIds"])
        if cursor is not None and (not valid_id(cursor) or cursor not in seen):
            raise ValidationError("Checkpoint cursor is not an acknowledged identity.")
        if checkpoint["complete"]:
            return {"records": [], "relationships": [], "reviewRequired": [], "checkpoint": copy.deepcopy(checkpoint)}
    page = query_page(client, reference, kind=kind, team_id=team_id, cursor=cursor, limit=limit)
    records, links, failures = [], [], []
    for identifier in page["ids"]:
        if identifier in seen:
            raise ValidationError("Query repeated an acknowledged identity; checkpoint not advanced.")
        try:
            record, relationships = prepare_candidate(client, identifier, reference, kind=kind, team_id=team_id)
            records.append(record)
            links.extend(relationships)
        except CatalogStopped:
            raise  # A budget/network failure must not permanently skip this identity.
        except ValueError as error:
            failures.append({"wikidataId": identifier, "status": "REVIEW REQUIRED", "reason": str(error)})
    result = {"records": records, "relationships": links, "reviewRequired": failures,
              "source": "Wikidata", "license": "CC0-1.0", "completeRoster": False}
    if on_page is not None and (not callable(on_page) or on_page(copy.deepcopy(result)) is not True):
        raise ValidationError("Page was not acknowledged; checkpoint not advanced.")
    result["checkpoint"] = {"queryFingerprint": expected, "cursor": page["nextCursor"],
                            "seenIds": sorted(seen.union(page["ids"])), "complete": not page["hasMore"]}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--discover", action="store_true", help="Explicitly enable bounded Wikidata requests.")
    parser.add_argument("--search-competition", help="Inspect at most five candidate IDs; never auto-select one.")
    parser.add_argument("--reference", help="Reviewed competition/edition reference JSON.")
    parser.add_argument("--kind", choices=("teams", "players"), default="teams")
    parser.add_argument("--team-id", help="Validated team Q-ID for player discovery.")
    parser.add_argument("--max-requests", type=int, default=20)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--output", help="Optional local CC0-only preview bundle, never a Firestore upload.")
    parser.add_argument("--checkpoint", help="A previous local preview bundle or checkpoint JSON for the same query.")
    parser.add_argument("--prepared-output", help="Optional exact teams/players JSON for the existing confirmed importer.")
    args = parser.parse_args(argv)
    if not args.discover:
        print("OFFLINE: provide --discover plus --search-competition or a reviewed --reference. No requests made.")
        return 0
    client = CatalogClient(args.max_requests)
    try:
        if args.search_competition:
            rows = client.search_competition(args.search_competition)
            for row in rows:
                print(f"{row['wikidataId']} | {row['label']} | REVIEW REQUIRED")
            print(f"Candidates: {len(rows)}; no competition identity auto-approved.")
        else:
            if not args.reference:
                raise ValidationError("Provide a reviewed --reference JSON before entity traversal.")
            with Path(args.reference).open(encoding="utf-8-sig") as handle:
                reference = json.load(handle, object_pairs_hook=reject_duplicate_fields)
            checkpoint = None
            if args.checkpoint:
                with Path(args.checkpoint).open(encoding="utf-8-sig") as handle:
                    checkpoint = json.load(handle, object_pairs_hook=reject_duplicate_fields)
                if isinstance(checkpoint, dict) and "checkpoint" in checkpoint:
                    checkpoint = checkpoint["checkpoint"]
            result = discover_page(client, reference, kind=args.kind, team_id=args.team_id, limit=args.limit, checkpoint=checkpoint)
            for record in result["records"]:
                print(f"{record['name']} | {record['wikidataId']} | IDENTITY VERIFIED; see relationship status separately")
            print(f"Validated identities: {len(result['records'])}; review required: {len(result['reviewRequired'])}; imported: 0")
            if args.output:
                save_json_atomic(Path(args.output), result)
                print("Saved a local CC0 preview bundle; extract its records array for the existing confirmed importer.")
            if args.prepared_output:
                save_json_atomic(Path(args.prepared_output), {args.kind: result["records"]})
                print("Saved validated CC0 identities only. Relationships remain separate; production import still requires preview and approval.")
        print(f"Wikidata requests: {client.requests_used}/{client.max_requests}; API-Football requests: 0; production writes: 0.")
        return 0
    except (ValidationError, OSError, UnicodeError, ValueError):
        print("REVIEW REQUIRED: bounded Wikidata discovery incomplete; no import or automatic retry occurred.")
        print(f"Wikidata requests attempted: {client.requests_used}/{client.max_requests}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

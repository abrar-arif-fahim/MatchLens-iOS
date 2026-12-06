"""Bounded real CC0 catalog preparation. No Firebase or API-Football operations.

Identity files are durable, importer-compatible outputs. Relationship evidence is
separate; historical/unqualified claims are never presented as current rosters.
"""

import argparse
import json
import sys
from pathlib import Path
from datetime import datetime, timezone

from discover_football_catalog import (CatalogClient, CatalogStopped, SCOPES, verify_competition, checked_reference,
                                     query_page, prepare_candidate, statement_ids)
from football_identity_sync import fingerprint, _validate_records
from prepare_multiple_players import save_json_atomic, valid_id, ValidationError as WikidataValidationError
from validate_match_schema import ValidationError, reject_duplicate_fields, require_text


ROOT = Path(__file__).resolve().parent.parent
FACTS = {"P31", "P279", "P17", "P131", "P159", "P118", "P1923", "P54", "P21", "P106", "P569", "P27", "P413", "P641", "P3450", "P580", "P582"}


def national_name(value):
    # Gender/type are checked separately against descriptions and statements.
    # These words vary between legitimate English national-team aliases.
    from prepare_multiple_players import normalize_name
    return " ".join(word for word in normalize_name(value).split() if word not in {"men", "s", "association"})


def application_short_names():
    """Reuse existing local application abbreviations, not new Wikidata facts."""
    from preview_multiple_teams import validate_team_records
    path = ROOT / "Backend" / "output" / "teams_prepared.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_fields)
    return {row["wikidataId"]: row["shortName"] for row in validate_team_records(data)}


def prepared_rows(state, kind):
    """Changed identities remain in evidence, but never count as import-ready."""
    from catalog_quality import position_issue
    return [row for key, row in state[kind].items() if f"changed:{kind}:{key}" not in state["review"]
            and f"quality:{kind}:{key}" not in state["review"]
            and (kind != "players" or position_issue(row["position"]) is None)]


def review_candidate_labels(state, candidates, entities):
    """Keep unusual canonical labels as evidence, never rewrite from an alias."""
    from prepare_multiple_players import normalize_name
    from discover_team_ids import english_aliases
    expected = {normalize_name(item["name"]) for item in candidates if item["kind"] == "players"}
    for key, row in state["players"].items():
        if normalize_name(row["name"]) not in expected and any(normalize_name(alias) in expected for alias in english_aliases(entities.get(key, {}))):
            state["review"]["quality:players:" + key] = "Canonical source label differs from the candidate name; alias-supported identity needs manual label review. Original label preserved."


def run_candidates(client, candidate_file, output, cache_path, *, refresh=False, title_batch=False):
    """API-only alternative when SPARQL is throttled. Names are candidates only.

    No ID is guessed; every matching entity is inspected. Identity-only national
    profiles may be prepared without asserting an unverified tournament edition.
    """
    from discover_team_ids import club_name, english_aliases, english_description, other_section, statement_ids
    from football_identity_sync import prepare_wikidata_identity
    from prepare_multiple_players import english_label, normalize_name, birth_date
    items = json.loads(Path(candidate_file).read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_fields)
    if not isinstance(items, dict) or set(items) != {"candidates"} or not isinstance(items["candidates"], list):
        raise ValidationError("Provide a candidates array; names are not verified facts.")
    # Validate the entire local list before creating outputs or requesting data.
    for item in items["candidates"]:
        if (not isinstance(item, dict) or set(item) != {"kind", "name", "scope"}
                or not isinstance(item["kind"], str) or item["kind"] not in {"teams", "players", "national"}
                or not isinstance(item["scope"], str) or item["scope"] not in SCOPES):
            raise ValidationError("Invalid candidate input.")
        require_text(item["name"], "Candidate name")
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    state = load_state(output / "catalog_checkpoint.json")
    short_names = application_short_names()
    for identifier, row in state["teams"].items():
        if identifier in short_names:
            row["shortName"] = short_names[identifier]
    if refresh:
        state["pages"] = {key: value for key, value in state["pages"].items() if not key.startswith("candidate:")}
    if Path(cache_path).exists() and not refresh:
        cache = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        if not isinstance(cache, dict) or any(not valid_id(k) or not isinstance(v, dict) or v.get("id") != k for k, v in cache.items()):
            raise ValidationError("CC0 cache is invalid.")
        client.entities.update(cache)
    review_candidate_labels(state, items["candidates"], client.entities)
    duplicates = 0
    def search(name, *, national=False, players=False):
        if not title_batch: return client.search_competition(name)
        matches = []
        normalizer = national_name if national else club_name
        for identifier, entity in client.entities.items():
            try: names = [english_label(entity)] + english_aliases(entity)
            except WikidataValidationError: continue
            if players:
                # An exact article title can identify a place or wine. It must
                # not hide a footballer's identically named search candidate.
                classes = statement_ids(entity, "P31", classification=True)
                human = any(normalize_name(client.entities.get(key, {}).get("labels", {}).get("en", {}).get("value", "")) == "human" for key in classes)
                if not human: continue
            if any(normalizer(label) == normalizer(name) for label in names):
                matches.append({"wikidataId": identifier})
        # A missing article title is not proof that the entity does not exist.
        # Search just this unresolved name, with the same bounded request budget.
        return matches or client.search_competition(name + (" association football" if players else ""))

    def save():
        for kind in ("teams", "players"):
            rows = prepared_rows(state, kind)
            save_json_atomic(output / (kind + "_prepared.json"), {kind: sorted(rows, key=lambda row: row["wikidataId"])})
        save_json_atomic(output / "catalog_checkpoint.json", state)
        save_json_atomic(Path(cache_path), {key: {"id": key, "labels": row.get("labels", {}), "descriptions": row.get("descriptions", {}),
                                               "aliases": row.get("aliases", {}), "claims": {p:v for p,v in row.get("claims", {}).items() if p in FACTS}}
                                           for key, row in client.entities.items()})

    if title_batch:
        titles = sorted({item["name"] for item in items["candidates"]}
                        | {value[0] for key, value in SCOPES.items() if key not in state["references"]})
        # Club/player entities can be large. Keep title groups small and save
        # each successful cache tranche before another request can fail.
        for start in range(0, len(titles), 8):
            group = titles[start:start + 8]
            known_names = set()
            if not refresh:
                for entity in client.entities.values():
                    try: names = [english_label(entity)] + english_aliases(entity)
                    except WikidataValidationError: continue
                    known_names.update(club_name(name) for name in names)
            if refresh or any(club_name(title) not in known_names for title in group):
                client.get_entities_by_titles(group)
            save()
            print(f"Candidate title cache: {min(start + 8, len(titles))}/{len(titles)}; requests {client.requests_used}/{client.max_requests}", flush=True)
        # Warm claims for requested identities, not every taxonomy node retained
        # from earlier runs; recursive cache-wide warming wastes the request cap.
        requested = {club_name(item["name"]) for item in items["candidates"]}
        identities = []
        for key, entity in client.entities.items():
            try: names = [english_label(entity)] + english_aliases(entity)
            except WikidataValidationError: continue
            if any(club_name(name) in requested for name in names): identities.append(key)
        prefetch(client, identities)

    # Resolve a scope once using exact names, statements and country, not result order.
    def reference_for(scope, membership_ids=()):
        if scope in state["references"]:
            verify_competition(client, state["references"][scope])
            state["review"].pop(scope, None)
            return state["references"][scope]
        name = SCOPES[scope][0]
        candidates = search(name)
        # A club's explicit P118 can resolve a generic league name that search
        # ranks below unrelated sports. These are candidates, never guessed IDs.
        ids = {row["wikidataId"] for row in candidates} | set(membership_ids)
        candidates = [{"wikidataId": key} for key in sorted(ids)]
        prefetch(client, [r["wikidataId"] for r in candidates])
        matches = []
        def verify_rows(rows):
            approved = []
            for row in rows:
                ref = {"scope": scope, "competitionWikidataId": row["wikidataId"], "expectedCompetitionName": name,
                       "gender": "men", "level": "senior", "evidence": "Requested senior men's scope; exact Wikidata name, football classification and geographic statements reviewed. Seasonal membership separate."}
                try:
                    verify_competition(client, ref); approved.append(ref)
                except CatalogStopped: raise
                except (ValidationError, WikidataValidationError): pass
            return approved
        matches = verify_rows(candidates)
        if not matches and SCOPES[scope][1] is not None:
            # Generic names such as Serie A also identify hockey/rugby leagues.
            # One more specific search still requires every identity check.
            candidates = client.search_competition(name + " " + SCOPES[scope][1] + " football")
            prefetch(client, [r["wikidataId"] for r in candidates])
            matches = verify_rows(candidates)
        if len(matches) != 1:
            raise ValidationError("No unique verified competition reference; candidate skipped.")
        state["references"][scope] = matches[0]
        state["review"].pop(scope, None)
        return matches[0]

    stop = None
    for item in items["candidates"]:
        try:
            token = "candidate:" + fingerprint(item)
            if state["pages"].get(token, {}).get("complete") and token not in state["review"]:
                continue
            kind = "players" if item["kind"] == "players" else "teams"
            candidates = search(item["name"], national=item["kind"] == "national", players=kind == "players")
            prefetch(client, [r["wikidataId"] for r in candidates])
            matches = []
            reasons = []
            for candidate in candidates:
                identifier = candidate["wikidataId"]
                entity = client.get_entity(identifier)
                normalizer = club_name if item["kind"] == "teams" else national_name if item["kind"] == "national" else normalize_name
                try:
                    names = [english_label(entity)] + english_aliases(entity)
                except WikidataValidationError:
                    continue  # An unlabeled candidate cannot terminate a valid batch.
                if not any(normalizer(n) == normalizer(item["name"]) for n in names) or other_section(english_description(entity), description=True):
                    continue
                if kind == "players" and normalize_name(english_label(entity)) != normalize_name(item["name"]):
                    reasons.append(identifier + ": Canonical source name differs from the candidate name; alias-supported identity requires manual label review.")
                    continue
                try:
                    if item["kind"] == "national":
                        countries = statement_ids(entity, "P17")
                        if len(countries) != 1: raise ValidationError("National country is ambiguous.")
                        country = english_label(client.get_entity(countries[0]))
                        ref = {"wikidataId": identifier, "expectedName": english_label(entity), "expectedCountry": country,
                               "countryWikidataId": countries[0], "shortName": english_label(entity), "teamKind": "national",
                               "gender": "men", "level": "senior", "evidence": "Exact identity, country and senior national football classification reviewed; no edition participation inferred."}
                        record = prepare_wikidata_identity("teams", ref, client.get_entity)
                        links = [{"subjectId": record["teamId"], "scope": item["scope"], "status": "REVIEW REQUIRED",
                                  "reason": "Identity verified; this search does not establish edition participation.", "source": "Wikidata", "license": "CC0-1.0"}]
                    elif kind == "teams":
                        ref = reference_for(item["scope"], statement_ids(entity, "P118"))
                        record, links = prepare_candidate(client, identifier, ref, kind="teams")
                    else:
                        # Follow only an actual P54 statement to an already verified
                        # in-scope club. Historical links do not become current rosters.
                        # The shared helper's classification=True option reads
                        # ALL non-deprecated ranks/dates. Here that is intentional:
                        # a historic P54 must survive a different preferred team.
                        possible = [team for team in statement_ids(entity, "P54", classification=True) if team in state["teams"]]
                        if not possible: raise ValidationError("No previously verified in-scope team relationship.")
                        record = links = None
                        for team in possible:
                            for ref in state["references"].values():
                                if SCOPES[ref["scope"]][2] != "club": continue
                                try:
                                    record, links = prepare_candidate(client, identifier, ref, kind="players", team_id=team)
                                    break
                                except CatalogStopped: raise
                                except (ValidationError, WikidataValidationError): continue
                            if record is not None: break
                        if record is None: raise ValidationError("Player facts or scoped historical relationship could not be verified.")
                    matches.append((record, links))
                except CatalogStopped: raise
                except (ValidationError, WikidataValidationError) as error:
                    reasons.append(identifier + ": " + str(error))
                    continue
            if len(matches) != 1:
                reason = "Multiple fully validated candidates; no candidate auto-selected." if len(matches) > 1 else "; ".join(reasons) or "No matching labeled candidate with an allowed team/player identity."
                state["review"][token] = reason
            else:
                record, links = matches[0]; identifier = record["wikidataId"]
                if kind == "teams" and identifier in short_names:
                    record["shortName"] = short_names[identifier]
                previous = state[kind].get(identifier)
                if previous is not None and previous != record:
                    state["review"][f"changed:{kind}:{identifier}"] = "Changed identity excluded pending review."
                else:
                    duplicates += int(previous is not None)
                    state[kind][identifier] = record
                    for link in links:
                        if link not in state["relationships"]: state["relationships"].append(link)
                    state["review"].pop(token, None)
                    print(kind, record["name"], identifier, "IDENTITY VERIFIED", flush=True)
            state["pages"][token] = {"complete": True}
            save()
        except CatalogStopped as error:
            stop = str(error); save(); break
        except (ValidationError, WikidataValidationError) as error:
            state["review"]["candidate:" + fingerprint(item)] = str(error)
            save()
    summary = {"source": "Wikidata", "license": "CC0-1.0", "teams": len(prepared_rows(state, "teams")), "players": len(prepared_rows(state, "players")),
               "reviewRequired": len(state["review"]), "duplicatesThisRun": duplicates, "requestsThisRun": client.requests_used,
               "stopReason": stop, "productionImports": 0, "relationshipsUnresolved": sum(r["status"] != "VERIFIED" for r in state["relationships"]),
               "relationshipsVerified": sum(r["status"] == "VERIFIED" for r in state["relationships"]),
               "preparedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")}
    save_json_atomic(output / "discovery_summary.json", summary)
    return summary


def prefetch(client, identifiers):
    for offset in range(0, len(identifiers), 40):
        client.get_entities(identifiers[offset:offset + 40])
    related = set()
    for identifier in identifiers:
        entity = client.entities.get(identifier, {})
        for prop in FACTS - {"P118", "P1923", "P54", "P569"}:
            try:
                related.update(statement_ids(entity, prop))
            except (ValidationError, WikidataValidationError):
                # This is only speculative cache warming. A missing/unknown
                # optional claim must not terminate all other identities. The
                # actual required-field validators still run without exceptions.
                continue
    missing = sorted(related - client.entities.keys())
    for offset in range(0, len(missing), 40):
        client.get_entities(missing[offset:offset + 40])


def load_state(path):
    if not path.exists():
        return {"version": 1, "teams": {}, "players": {}, "references": {}, "relationships": [], "review": {}, "pages": {}}
    value = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_fields)
    if (not isinstance(value, dict) or set(value) != {"version", "teams", "players", "references", "relationships", "review", "pages"}
            or value["version"] != 1 or any(not isinstance(value[k], dict) for k in ("teams", "players", "references", "review", "pages"))
            or not isinstance(value["relationships"], list)):
        raise ValidationError("Invalid catalog checkpoint; no discovery was resumed.")
    for kind in ("teams", "players"):
        if value[kind]:
            _validate_records(kind, list(value[kind].values()))
        for identifier, record in value[kind].items():
            if identifier != record["wikidataId"]:
                raise ValidationError("Catalog checkpoint identity key is inconsistent.")
            if kind == "players":
                from catalog_quality import position_issue
                issue = position_issue(record["position"])
                if issue:
                    value["review"]["quality:players:" + identifier] = issue
    for scope, reference in value["references"].items():
        checked_reference(reference)
        if scope != reference["scope"]:
            raise ValidationError("Catalog checkpoint scope key is inconsistent.")
        # A later unique verification supersedes an earlier failed search.
        value["review"].pop(scope, None)
    return value


def run_batch(client, output, cache_path, *, teams_per_scope=6, players_per_team=3, refresh=False):
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    checkpoint = output / "catalog_checkpoint.json"
    state = load_state(checkpoint)
    short_names = application_short_names()
    for identifier, row in state["teams"].items():
        if identifier in short_names:
            row["shortName"] = short_names[identifier]
    duplicates = 0
    if refresh:
        state["pages"] = {}  # Re-discover and compare, never overwrite changed identities silently.
    if Path(cache_path).exists() and not refresh:
        cached = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        if not isinstance(cached, dict) or any(not valid_id(k) or not isinstance(v, dict) or v.get("id") != k for k, v in cached.items()):
            raise ValidationError("CC0 entity cache is invalid; clear/review it without changing verified output records.")
        client.entities.update(cached)

    def save():
        for kind in ("teams", "players"):
            ready = prepared_rows(state, kind)
            save_json_atomic(output / (kind + "_prepared.json"), {kind: sorted(ready, key=lambda row: row["wikidataId"])})
        save_json_atomic(checkpoint, state)
        # CC0-only cache: no pictures, media URLs, provider IDs or credentials.
        cache = {key: {"id": key, "labels": row.get("labels", {}), "descriptions": row.get("descriptions", {}),
                       "aliases": row.get("aliases", {}), "claims": {p: v for p, v in row.get("claims", {}).items() if p in FACTS}}
                 for key, row in client.entities.items()}
        save_json_atomic(Path(cache_path), cache)

    def page(reference, kind, team_id=None, limit=5):
        nonlocal duplicates
        key = fingerprint({"scope": reference, "kind": kind, "team": team_id})
        entry = state["pages"].get(key)
        if entry and entry.get("complete"):
            return entry.get("ids", [])
        cursor = entry.get("cursor") if isinstance(entry, dict) else None
        rows = query_page(client, reference, kind=kind, team_id=team_id, cursor=cursor, limit=limit)
        identifiers = rows["ids"]
        prefetch(client, identifiers)
        for identifier in identifiers:
            try:
                record, links = prepare_candidate(client, identifier, reference, kind=kind, team_id=team_id)
                if kind == "teams" and identifier in short_names:
                    record["shortName"] = short_names[identifier]
                previous = state[kind].get(identifier)
                if previous is not None and previous != record:
                    state["review"][f"changed:{kind}:{identifier}"] = "Changed CC0 identity fields; earlier record excluded from import pending review."
                else:
                    if previous is not None:
                        duplicates += 1
                    state[kind][identifier] = record
                    for link in links:
                        if link not in state["relationships"]:
                            state["relationships"].append(link)
                print(f"{kind}: {record['name']} | {identifier} | IDENTITY VERIFIED; relationship separate")
                save()  # A later rate limit never loses an earlier validated identity.
            except CatalogStopped:
                save(); raise
            except (ValidationError, WikidataValidationError) as error:
                state["review"][key + identifier] = str(error)
        # Advance only after every item in the page is processed or reviewed.
        prior_ids = entry.get("ids", []) if isinstance(entry, dict) else []
        state["pages"][key] = {"cursor": rows["nextCursor"], "complete": not rows["hasMore"], "ids": sorted(set(prior_ids + identifiers))}
        save()
        return state["pages"][key]["ids"]

    stopped = None
    try:
        ordered = sorted(SCOPES, key=lambda scope: (not scope.startswith("worldCup"), scope))
        for scope in ordered:
            name, country, team_kind = SCOPES[scope]
            reference = state["references"].get(scope)
            if reference is None:
                candidates = client.search_competition(name)
                prefetch(client, [row["wikidataId"] for row in candidates])
                verified = []
                for candidate in candidates:
                    proposal = {"scope": scope, "competitionWikidataId": candidate["wikidataId"],
                                "expectedCompetitionName": name, "gender": "men", "level": "senior",
                                "evidence": "Explicit requested men's senior scope; exact Wikidata label/aliases, football classification and participant identity checks. No current-season membership inferred."}
                    try:
                        verify_competition(client, proposal)
                        verified.append(proposal)
                    except CatalogStopped:
                        raise
                    except (ValidationError, WikidataValidationError):
                        pass
                if len(verified) != 1:
                    state["review"][scope] = "Competition not uniquely verified; no candidate auto-selected."
                    save(); continue
                reference = verified[0]
                state["references"][scope] = reference
                save()
            print("Checking scope:", scope)
            verify_competition(client, reference)
            team_ids = page(reference, "teams", limit=teams_per_scope)
            for identifier in team_ids:
                if identifier in state["teams"]:
                    page(reference, "players", identifier, players_per_team)
    except CatalogStopped as error:
        stopped = str(error)
    finally:
        save()
    summary = {"source": "Wikidata", "license": "CC0-1.0", "teams": len(prepared_rows(state, "teams")),
               "players": len(prepared_rows(state, "players")), "reviewRequired": len(state["review"]),
               "relationshipsVerified": sum(row["status"] == "VERIFIED" for row in state["relationships"]),
               "relationshipsUnresolved": sum(row["status"] != "VERIFIED" for row in state["relationships"]),
               "requestsThisRun": client.requests_used, "stopReason": stopped, "productionImports": 0,
               "duplicatesThisRun": duplicates,
               "preparedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
               "cachePolicy": "Fresh entity requests" if refresh else "Explicit resumable CC0 cache; use --refresh to recheck source changes",
               "warning": "Identity coverage only; seasonal/current roster completeness is not claimed."}
    save_json_atomic(output / "discovery_summary.json", summary)
    return summary


def main(argv=None):
    # Windows console encodings can otherwise abort on real player names.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--refresh", action="store_true", help="Recheck current Wikidata claims; quarantine changed identities rather than overwrite them.")
    parser.add_argument("--candidates", type=Path, help="Use reviewed candidate names via the entity API when SPARQL is throttled; never selects the first result.")
    parser.add_argument("--title-batch", action="store_true", help="Resolve multiple candidate titles in each official Wikidata API request, retaining full validation.")
    parser.add_argument("--max-requests", type=int, default=120)
    parser.add_argument("--teams-per-scope", type=int, default=6)
    parser.add_argument("--players-per-team", type=int, default=3)
    parser.add_argument("--output", type=Path, default=ROOT / "Backend" / "output" / "catalog")
    args = parser.parse_args(argv)
    if not args.discover:
        print("OFFLINE: add --discover to authorize bounded CC0 requests. No Firebase operations.")
        return 0
    if not 1 <= args.teams_per_scope <= 20 or not 1 <= args.players_per_team <= 20:
        parser.error("Page sizes must be 1..20.")
    try:
        if args.candidates:
            summary = run_candidates(CatalogClient(args.max_requests, interval=7.0), args.candidates, args.output, ROOT / ".build" / "catalog_entity_cache.json", refresh=args.refresh, title_batch=args.title_batch)
            print(json.dumps(summary, indent=2))
            return 1 if summary["stopReason"] else 0
        summary = run_batch(CatalogClient(args.max_requests), args.output,
                            ROOT / ".build" / "catalog_entity_cache.json",
                            teams_per_scope=args.teams_per_scope, players_per_team=args.players_per_team, refresh=args.refresh)
        print(json.dumps(summary, indent=2))
        return 1 if summary["stopReason"] else 0
    except (ValidationError, WikidataValidationError) as error:
        print("CATALOG REVIEW REQUIRED: " + str(error))
        print("Verified earlier batches were not imported or deleted.")
        return 1
    except (OSError, ValueError):
        print("FAILED: catalog input/output invalid; verified earlier batches were not imported or deleted.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify edition participation separately from identity and historical rosters."""

from discover_football_catalog import SCOPES, verify_competition
from discover_team_ids import statement_ids, english_aliases, other_section, english_description
from prepare_multiple_players import english_label, normalize_name
from validate_match_schema import ValidationError


def edition_participants(client, scope, edition, reference=None):
    """An exact edition and explicit statements are required; no calendar guessing.

    Domestic selected seasons are 2026–27. World Cup scopes identify the 2022 and
    2026 editions. A generic P118 league claim cannot satisfy this function.
    """
    if not isinstance(scope, str) or scope not in SCOPES or not isinstance(edition, dict):
        raise ValidationError("A supported scope and explicit edition entity are required.")
    expected = ("2026–27 " + SCOPES[scope][0]) if not scope.startswith("worldCup") else SCOPES[scope][0]
    names = [english_label(edition)] + english_aliases(edition)
    if not any(normalize_name(n) == normalize_name(expected) for n in names):
        raise ValidationError("Edition name does not match the explicitly selected season.")
    if other_section(english_description(edition), description=True):
        raise ValidationError("Excluded women's/youth/reserve edition.")
    if scope.startswith("worldCup"):
        ref = {"scope": scope, "competitionWikidataId": edition["id"], "expectedCompetitionName": expected,
               "gender": "men", "level": "senior", "evidence": "Exact edition name, football classification and explicit P1923 participant statements."}
        verify_competition(client, ref)
    else:
        if reference is None:
            raise ValidationError("No verified parent league reference is available.")
        verify_competition(client, reference)
        if reference["competitionWikidataId"] not in statement_ids(edition, "P3450", classification=True):
            raise ValidationError("Edition has no explicit P3450 link to the verified league.")
        pending = statement_ids(edition, "P31", classification=True)
        seen = set(); classified = False
        for depth in range(4):
            parents = set()
            for key in pending:
                if key in seen: continue
                if len(seen) >= 20: raise ValidationError("Edition classification budget exceeded.")
                seen.add(key); item = client.get_entity(key)
                label = normalize_name(english_label(item))
                if label in {"sports season", "sports competition edition", "association football league season", "sports season of a sports competition", "association football competition season"}:
                    classified = True; break
                parents.update(statement_ids(item, "P279", classification=True))
            if classified: break
            pending = sorted(parents)
        if not classified: raise ValidationError("Season classification requires review.")
    participants = statement_ids(edition, "P1923", classification=True)
    if not participants: raise ValidationError("Edition has no explicit P1923 participants; no clubs inferred from historical P118.")
    return [{"subjectId": "wikidata_" + key, "targetId": "wikidata_" + edition["id"],
             "scope": scope, "editionName": english_label(edition), "property": "P1923",
             "status": "VERIFIED", "source": "Wikidata", "license": "CC0-1.0",
             "verificationMeaning": "Explicit Wikidata claim only; independent sporting-authority corroboration was not performed.",
             "currentRosterVerified": False,
             "reason": "Explicit participation in the verified named edition; no current roster inferred."}
            for key in participants]


def main(argv=None):
    import argparse
    import json
    from pathlib import Path
    from discover_football_catalog import CatalogClient, CatalogStopped
    from prepare_catalog_batch import load_state, FACTS
    from prepare_multiple_players import save_json_atomic
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--input", type=Path, default=Path(__file__).parent / "output/catalog_expansion")
    parser.add_argument("--max-requests", type=int, default=20)
    args = parser.parse_args(argv)
    if not args.discover:
        print("OFFLINE: add --discover to inspect named editions; no requests made.")
        return 0
    if not 1 <= args.max_requests <= 40:
        parser.error("Edition request budget must be 1..40.")
    client = CatalogClient(args.max_requests, interval=7)
    cache = Path(__file__).resolve().parent.parent / ".build/catalog_entity_cache.json"
    try:
        state = load_state(args.input / "catalog_checkpoint.json")
        if cache.exists(): client.entities.update(json.loads(cache.read_text(encoding="utf-8")))
    except (ValueError, OSError):
        print("Edition input/checkpoint/cache is missing or invalid; no requests were made.")
        return 1
    titles = {scope: (name if scope.startswith("worldCup") else "2026–27 " + name) for scope, (name, _, _) in SCOPES.items()}
    results = []; candidates = []; stop = None
    try:
        ids = client.get_entities_by_titles(list(titles.values()))
        for scope, title in titles.items():
            matches = []
            for key in ids:
                entity = client.get_entity(key)
                try: names = [english_label(entity)] + english_aliases(entity)
                except ValueError: continue
                if any(normalize_name(name) == normalize_name(title) for name in names): matches.append(entity)
            if len(matches) != 1:
                results.append({"scope": scope, "status": "REVIEW REQUIRED", "reason": "Named edition unavailable or ambiguous; no participation assumed."}); continue
            edition = matches[0]
            try:
                links = edition_participants(client, scope, edition, state["references"].get(scope))
                client.get_entities([link["subjectId"][9:] for link in links][:40])
                extra = [link["subjectId"][9:] for link in links][40:]
                for start in range(0,len(extra),40): client.get_entities(extra[start:start+40])
                for link in links:
                    key = link["subjectId"][9:]
                    try: name = english_label(client.get_entity(key))
                    except ValueError: continue
                    candidates.append({"kind": "national" if scope.startswith("worldCup") else "teams", "name": name, "scope": scope})
                results.append({"scope": scope, "editionWikidataId": edition["id"], "status": "VERIFIED", "relationships": links,
                                "notice": "Participant identities still require the existing full team validators before importing."})
            except CatalogStopped: raise
            except ValueError as error:
                results.append({"scope": scope, "status": "REVIEW REQUIRED", "reason": str(error)})
    except CatalogStopped as error:
        stop = str(error)
    finally:
        save_json_atomic(cache, {key: {"id": key, "labels": row.get("labels", {}), "descriptions": row.get("descriptions", {}),
            "aliases": row.get("aliases", {}), "claims": {p:v for p,v in row.get("claims", {}).items() if p in FACTS}}
            for key,row in client.entities.items()})
        save_json_atomic(args.input / "season_participation.json", {"source": "Wikidata", "license": "CC0-1.0", "editions": results, "stopReason": stop,
                           "requests": client.requests_used, "productionWrites": 0})
        unique = { (row["scope"],row["name"]):row for row in candidates }
        save_json_atomic(args.input / "edition_candidates.json", {"candidates":list(unique.values())})
    print("Edition checks:",[(r["scope"],r["status"]) for r in results],"requests",client.requests_used,"stop",stop)
    return 1 if stop else 0


if __name__ == "__main__":
    raise SystemExit(main())

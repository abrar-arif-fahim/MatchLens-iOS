"""Final catalog audit: explicit source reads, local reports, no database writes."""

import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

from catalog_quality import checked_citizenship, checked_position, position_issue, checked_country_claims, nationality_issue
from discover_football_catalog import CatalogClient, CatalogStopped, relationship
from discover_team_ids import statement_ids, english_aliases, verify_classification, verify_country, other_section, english_description
from football_identity_sync import _validate_records
from prepare_multiple_players import english_label, birth_date, normalize_name, save_json_atomic
from validate_match_schema import ValidationError, reject_duplicate_fields

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "Backend/output/catalog_final_review"


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_fields)


def reviewed_citizenship_correction(row, prior, get_entity):
    """Prepare one reviewed historical-source correction, never a database write.

    Caller must independently retrieve/verify the exact revision and corroborate
    the proposal. This helper checks identity/DOB and country type, not legal
    citizenship exhaustiveness. The original source claims remain in evidence.
    """
    _validate_records("players", [row])
    if (prior.get("id") != row["wikidataId"] or type(prior.get("revision")) is not int
            or prior["revision"] <= 0 or nationality_issue(row["nationality"]) is None):
        raise ValidationError("Correction requires matching identity, a reviewed revision and a confirmed bad stored country value.")
    entity = {"id": prior["id"], "labels": prior["labels"], "claims": {"P27": prior["P27"], "P569": prior["P569"]}}
    if normalize_name(english_label(entity)) != normalize_name(row["name"]) or birth_date(entity) != row["dateOfBirth"]:
        raise ValidationError("Historical name or date of birth does not match; no correction prepared.")
    proposed = dict(row)
    proposed["nationality"] = checked_citizenship(entity, get_entity)
    if nationality_issue(proposed["nationality"]): raise ValidationError("Replacement country remains invalid.")
    return proposed


def audit_player(row, client, *, fresh=False):
    """Compare stored identity fields with source claims without correcting them."""
    key = row["wikidataId"]; entity = client.get_entity(key)
    problems = []; current = {}
    for prop, required in (("P31", "human"), ("P21", "male"), ("P106", "association football player")):
        try:
            labels = set()
            for value in statement_ids(entity, prop, classification=True):
                # One checked football occupation establishes this requirement;
                # unrelated occupations must not force extra source requests.
                try:
                    labels.add(normalize_name(english_label(client.get_entity(value))))
                except ValueError:
                    if prop != "P106": raise
                if prop == "P106" and labels & {required, "football player"}: break
            valid = required in labels or prop == "P106" and "football player" in labels
            if not valid or prop == "P21" and labels != {"male"}:
                problems.append(prop + " does not establish the reviewed men's football identity.")
        except ValueError as error: problems.append(prop + ": " + str(error))
    for field, read in (("name", lambda: english_label(entity)), ("dateOfBirth", lambda: birth_date(entity)),
                        ("nationality", lambda: checked_citizenship(entity, client.get_entity)),
                        ("position", lambda: checked_position(entity, client.get_entity))):
        try:
            value = read(); current[field] = value
            if value != row[field]: problems.append(field + " differs from the checked source; manual review required.")
        except ValueError as error:
            problems.append(field + ": " + str(error))
    issue = position_issue(row["position"])
    if issue: problems.append("Stored position: " + issue)
    return {"documentId": row["documentId"], "name": row["name"], "sourceFreshThisAudit": fresh,
            "sourceRevision": entity.get("lastrevid"), "status": "REVIEW REQUIRED" if problems else "SOURCE CHECK PASSED",
            "issues": problems, "checkedSourceValues": current,
            "citizenshipMeaning": "P27 source claims, not sporting-nationality or sole/current legal citizenship proof.",
            "affiliationPolicy": "No current club is stored in the six managed fields; P54 history is not a current roster.",
            "deathDateSourceClaims": [s.get("mainsnak", {}).get("datavalue", {}).get("value") for s in entity.get("claims", {}).get("P570", []) if s.get("rank") != "deprecated"]}


def audit_team(row, client, references, season_claims):
    """Check identity separately from current-season membership or qualification."""
    entity = client.get_entity(row["wikidataId"])
    names = [english_label(entity)] + english_aliases(entity)
    identity = any(normalize_name(row["name"]) == normalize_name(name) for name in names)
    problems = []
    if not identity: problems.append("Prepared name no longer matches source labels/aliases.")
    if other_section(english_label(entity)) or other_section(english_description(entity), description=True):
        problems.append("Excluded women's/youth/reserve source section.")
    try:
        country = checked_country_claims(entity, "P17", client.get_entity)
        if row["country"] == "England" and country == "United Kingdom":
            verify_country(entity, "England", client)
        elif country != row["country"]:
            problems.append("Country differs from the checked source; no replacement guessed.")
    except ValueError as error: problems.append(str(error))
    # Reuse the already reviewed, explicit club/national distinction.
    national = "national" in row["name"].lower()
    if not national:
        try: verify_classification(entity, client)
        except ValueError as error: problems.append(str(error))
    else:
        from football_identity_sync import _national_classification, _EntityCache
        try: _national_classification(entity, _EntityCache(client.get_entity))
        except ValueError as error: problems.append(str(error))
    memberships = statement_ids(entity, "P118", classification=True)
    scopes = [scope for scope, ref in references.items() if not scope.startswith("worldCup") and ref["competitionWikidataId"] in memberships]
    if not national and not scopes: problems.append("No checked Big Five historical/undated league association remains.")
    claims = [link for edition in season_claims for link in edition.get("relationships", []) if link["subjectId"] == row["teamId"]]
    return {"teamId": row["teamId"], "name": row["name"], "identityStatus": "REVIEW REQUIRED" if problems else "SOURCE CHECK PASSED",
            "issues": problems, "kind": "national" if national else "club", "historicalOrUndatedLeagueScopes": scopes,
            "namedEditionSourceClaims": [{"scope":r["scope"],"editionName":r["editionName"]} for r in claims],
            "currentParticipationVerified": False,
            "scopeStatus": "NATIONAL_IDENTITY_PARTICIPATION_REQUIRES_REVIEW" if national else "IDENTITY_ONLY_HISTORICAL_OR_SOURCE_EDITION_ASSOCIATION",
            "notice": "Identity is retained; no current-season or qualifying claim is imported."}


def audit_affiliations(entity, review_date):
    """Keep P54 history separate; even an open-ended claim is not a roster."""
    rows = []
    for target in statement_ids(entity, "P54", classification=True):
        for link in relationship(entity, "P54", target, {}):
            end = link.get("endDate")
            link["auditStatus"] = "HISTORICAL_ENDED" if end and end < review_date else "CURRENT_AFFILIATION_NOT_ESTABLISHED"
            link["currentRosterVerified"] = False
            rows.append(link)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-sources", action="store_true", help="Enable bounded Wikidata reads only.")
    parser.add_argument("--max-requests", type=int, default=40)
    parser.add_argument("--source-cache", type=Path, default=ROOT / ".build/catalog_final_review_entities.json")
    args = parser.parse_args(argv)
    if not 1 <= args.max_requests <= 50: parser.error("Use a request budget of 1..50.")
    try:
        # This is an exported public-field snapshot, not a live Firestore read.
        # Server previews remain the existing importer's separate dry-run step.
        snapshot = load_json(OUT / "firestore_snapshot.json")
        new_players = load_json(ROOT / "Backend/output/catalog_expansion/imports/players_create_001.json")["players"]
        teams = load_json(ROOT / "Backend/output/catalog_expansion/imports/teams_create_001.json")["teams"]
        _validate_records("players", new_players); _validate_records("teams", teams)
        entities = load_json(args.source_cache if args.source_cache.exists() else ROOT / ".build/catalog_entity_cache.json")
        client = CatalogClient(args.max_requests, interval=7)
        client.entities.update(entities)
        if not args.refresh_sources:
            # A cache miss must stop this lookup, never silently contact Wikidata.
            def no_network(url):
                raise CatalogStopped("Source cache is incomplete; explicit --refresh-sources is required for network access.")
            client._json = no_network
        fresh = set()
        if args.refresh_sources:
            keys = [r["wikidataId"] for r in new_players + teams]
            for start in range(0, len(keys), 8):
                group = keys[start:start+8]
                for key in group: client.entities.pop(key, None)
                client.get_entities(group); fresh.update(group)
                print("Fresh identity sources",len(fresh),"requests",client.requests_used,flush=True)
            targets = set()
            for key in fresh:
                for prop in ("P27", "P413", "P17"):
                    targets.update(statement_ids(client.entities[key], prop, classification=True))
            targets = sorted(targets)
            for start in range(0,len(targets),8):
                group=targets[start:start+8]
                for key in group: client.entities.pop(key,None)
                client.get_entities(group)
        players = [audit_player(row, client, fresh=row["wikidataId"] in fresh) for row in snapshot["players"]]
        state = load_json(ROOT / "Backend/output/catalog_expansion/catalog_checkpoint.json")
        seasons = load_json(ROOT / "Backend/output/catalog_expansion/season_participation.json")["editions"]
        reviewed_teams = [audit_team(row, client, state["references"], seasons) for row in teams]
        new_ids = {row["documentId"] for row in new_players}
        save_json_atomic(OUT / "player_audit.json", {"players":players,"newImportIds":sorted(new_ids),
            "newImportsReviewed":len(new_ids),"newImportsRequiringReview":sum(r["documentId"] in new_ids and bool(r["issues"]) for r in players),
            "requests":client.requests_used,"productionWrites":0})
        save_json_atomic(OUT / "team_audit.json", {"teams":reviewed_teams,"productionWrites":0})
        today = datetime.now(timezone.utc).date().isoformat()
        affiliations = [link for row in new_players for link in audit_affiliations(client.get_entity(row["wikidataId"]), today)]
        save_json_atomic(OUT / "affiliation_review.json", {"reviewDate":today,"playersReviewed":len(new_players),
            "relationships":affiliations,"notice":"Raw date precision is preserved. No current-roster claim or affiliation write is proposed.",
            "productionWrites":0})
        safe = [row for row, review in zip(teams, reviewed_teams) if not review["issues"]]
        save_json_atomic(OUT / "teams_identity_prepared.json", {"teams":safe})
        print("Audited",len(players),"players and",len(teams),"team candidates; safe identity batch",len(safe),"teams. No database changes.")
        return 0
    except (ValueError, OSError, KeyError) as error:
        print("AUDIT INCOMPLETE:",type(error).__name__,"— check input, source availability or request budget. No writes.")
        return 1
    finally:
        if 'client' in locals():
            from prepare_catalog_batch import FACTS
            save_json_atomic(ROOT / ".build/catalog_final_review_entities.json", {key:{"id":key,"labels":e.get("labels",{}),
                "aliases":e.get("aliases",{}),"descriptions":e.get("descriptions",{}),"lastrevid":e.get("lastrevid"),
                "claims":{p:v for p,v in e.get("claims",{}).items() if p in FACTS or p=="P570"}} for key,e in client.entities.items()})


if __name__ == "__main__":
    raise SystemExit(main())

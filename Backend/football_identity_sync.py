"""Bulk identity discovery and CC0 sync plans; no import-time requests or writes.

Provider summaries are transient, never Firestore player/team fields. Checkpoints
contain only query metadata, IDs and hashes. A completed provider traversal is
not proof that the provider supplies a complete roster or that imports occurred.
"""

import copy
import hashlib
import json
import re
from catalog_quality import checked_position, checked_citizenship
from datetime import datetime, timezone

from discover_team_ids import (
    club_name, english_aliases, english_description, other_section,
    statement_ids, verify_classification, verify_country,
)
from prepare_multiple_players import birth_date, claim_values, english_label, normalize_name, valid_id
from preview_multiple_teams import validate_team_records
from import_multiple_players import FIELDS as PLAYER_FIELDS, validate_player_records
from validate_match_schema import ValidationError, require_text


TEAM_FIELDS = {"teamId", "wikidataId", "name", "shortName", "country", "source"}
PLAYER_RECORD_FIELDS = set(PLAYER_FIELDS) | {"documentId"}
MAX_DISCOVERY_PAGES = 1000


def fingerprint(value):
    """Stable comparison digest, without preserving provider response content."""
    try:
        canonical = json.dumps(value, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False, default=_json_timestamp)
    except (TypeError, ValueError):
        raise ValidationError("Snapshot cannot be represented as a stable JSON comparison digest.") from None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _json_timestamp(value):
    # Existing unrelated server timestamp fields may participate in conflict
    # detection. Keep nanoseconds if the Firebase timestamp supplies them.
    if isinstance(value, datetime) and value.utcoffset() is not None:
        utc = value.astimezone(timezone.utc)
        nano = getattr(value, "nanosecond", utc.microsecond * 1000)
        return {"__utcTimestamp": utc.strftime("%Y-%m-%dT%H:%M:%S"), "nanoseconds": nano}
    raise TypeError("Unsupported snapshot field type")


def positive_id(value):
    if type(value) is not int or value <= 0:
        raise ValidationError("A provider identity must be a positive numeric ID.")
    return value


def _scope(competition_id, season, review):
    from football_scope import scope_entry, reviewed_men_evidence
    entry = scope_entry(competition_id, season=season)
    expected_kind = "national" if competition_id == 1 else "club"
    if not reviewed_men_evidence(review, competition_id):
        raise ValidationError("REVIEW REQUIRED: independently reviewed senior men's competition scope is required.")
    return entry, expected_kind


def _summary(kind, row, expected_kind):
    if not isinstance(row, dict):
        raise ValidationError("Provider participant must be an object.")
    data = row.get("team" if kind == "teams" else "player")
    if not isinstance(data, dict):
        raise ValidationError("Provider participant identity is missing.")
    provider_id = positive_id(data.get("id"))
    name = data.get("name")
    require_text(name, "provider participant name")
    if kind == "teams":
        national = data.get("national")
        if type(national) is not bool or national != (expected_kind == "national"):
            raise ValidationError("REVIEW REQUIRED: club/national team type is missing or conflicts with the competition.")
        require_text(data.get("country"), "provider team country")
        if other_section(name):
            raise ValidationError("REVIEW REQUIRED: reserve, youth or women's team must not enter this scope.")
        return {"providerId": provider_id, "name": name, "country": data["country"], "national": national}
    # Provider player listings can omit birth/nationality. Preserve unknown data,
    # and let mapping verification require exact evidence instead of guessing it.
    birth = data.get("birth")
    return {"providerId": provider_id, "name": name,
            "dateOfBirth": birth.get("date") if isinstance(birth, dict) else None,
            "nationality": data.get("nationality")}


def discover_participants(client, competition_id, season, *, kind="teams", scope_review=None,
                          checkpoint=None, max_pages=10, on_checkpoint=None, on_page=None):
    """Request a bounded tranche; caller opts into requests by invoking this.

    Resume on the next page using checkpoint. records/countsThisRun refer ONLY
    to this invocation; previous provider summaries are deliberately not saved.
    A quota/network exception propagates, leaving the caller's checkpoint intact.
    Durable checkpoint callbacks REQUIRE on_page. This consumer receives only
    ephemeral identity summaries and must return exactly True after processing
    their reviewed CC0/mapping work. Only then is nextPage acknowledged. Never
    use the consumer to persist provider data before reuse permission exists.
    max_pages bounds requests, not a claimed number of teams or players.
    """
    _scope(competition_id, season, scope_review)
    if kind not in {"teams", "players"} or type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise ValidationError("Choose teams/players and a request-page budget between 1 and 100.")
    if on_checkpoint is not None and not callable(on_checkpoint):
        raise ValidationError("on_checkpoint must be an explicit callback or None.")
    if on_page is not None and not callable(on_page):
        raise ValidationError("on_page must be an explicit callback or None.")
    if on_checkpoint is not None and on_page is None:
        raise ValidationError("Saving progress requires a page consumer acknowledgement, otherwise identities could be lost.")
    parameters = {"league": competition_id, "season": season}
    token = fingerprint({"endpoint": "/" + kind, "parameters": parameters})
    state = {"queryFingerprint": token, "nextPage": 1, "seenProviderIds": [], "identityHashes": {},
             "totalPages": None, "complete": False}
    if checkpoint is not None:
        if not isinstance(checkpoint, dict) or set(checkpoint) != set(state):
            raise ValidationError("Invalid discovery checkpoint structure.")
        state = copy.deepcopy(checkpoint)
        if (state["queryFingerprint"] != token or type(state["nextPage"]) is not int
                or not 1 <= state["nextPage"] <= MAX_DISCOVERY_PAGES + 1
                or type(state["complete"]) is not bool or not isinstance(state["seenProviderIds"], list)
                or any(type(value) is not int or value <= 0 for value in state["seenProviderIds"])
                or len(state["seenProviderIds"]) > 100000
                or len(state["seenProviderIds"]) != len(set(state["seenProviderIds"]))
                or not isinstance(state["identityHashes"], dict)
                or set(state["identityHashes"]) != {str(value) for value in state["seenProviderIds"]}
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in state["identityHashes"].values())
                or (state["totalPages"] is not None and (type(state["totalPages"]) is not int
                    or not 1 <= state["totalPages"] <= MAX_DISCOVERY_PAGES))):
            raise ValidationError("Checkpoint is inconsistent or belongs to a different league, season or endpoint.")
        if state["totalPages"] is None and (state["nextPage"] != 1 or state["seenProviderIds"] or state["identityHashes"]):
            raise ValidationError("An initial checkpoint cannot skip an unacknowledged page.")
        if state["totalPages"] is not None and state["nextPage"] > state["totalPages"] + 1:
            raise ValidationError("Checkpoint page is beyond the next legitimate page.")
        if state["complete"] != (state["totalPages"] is not None and state["nextPage"] == state["totalPages"] + 1):
            raise ValidationError("Checkpoint completion/page values disagree.")
    seen = set(state["seenProviderIds"])
    records, hashes, duplicate_count, request_count = [], {
        int(key): value for key, value in state["identityHashes"].items()}, 0, 0
    expected_kind = "national" if competition_id == 1 else "club"
    while request_count < max_pages and not state["complete"]:
        page = state["nextPage"]
        # /teams is normally unpaginated; /players explicitly takes page.
        query = dict(parameters, **({"page": page} if kind == "players" else {}))
        if kind == "teams" and page != 1:
            raise ValidationError("REVIEW REQUIRED: unexpected teams pagination; no repeated endpoint request.")
        envelope = client.get("/" + kind, query)
        request_count += 1
        rows = envelope.get("response") if isinstance(envelope, dict) else None
        paging = envelope.get("paging") if isinstance(envelope, dict) else None
        if (not isinstance(rows, list) or type(envelope.get("results")) is not int
                or envelope["results"] != len(rows) or envelope.get("errors") not in ({}, [])
                or not isinstance(paging, dict) or type(paging.get("current")) is not int
                or type(paging.get("total")) is not int or paging["current"] != page
                or not page <= paging["total"] <= MAX_DISCOVERY_PAGES):
            raise ValidationError("Provider pagination/results are incomplete or inconsistent; checkpoint not advanced.")
        total = paging["total"]
        if state["totalPages"] is not None and state["totalPages"] != total:
            raise ValidationError("REVIEW REQUIRED: pagination changed; restart traversal rather than skip participants.")
        if kind == "teams" and total != 1:
            raise ValidationError("REVIEW REQUIRED: unsupported teams pagination.")
        if not rows and page < total:
            raise ValidationError("REVIEW REQUIRED: empty non-final page; traversal is incomplete.")
        # Validate a complete page before advancing its checkpoint.
        summaries = [_summary(kind, row, expected_kind) for row in rows]
        page_hashes = {}
        for summary in summaries:
            identifier, digest = summary["providerId"], fingerprint(summary)
            previous = hashes.get(identifier, page_hashes.get(identifier))
            if previous is not None and previous != digest:
                raise ValidationError("REVIEW REQUIRED: conflicting duplicate provider identities.")
            page_hashes[identifier] = digest
        page_records, page_seen = [], set()
        for summary in summaries:
            identifier = summary["providerId"]
            if identifier not in seen and identifier not in page_seen:
                page_records.append(summary)
                page_seen.add(identifier)
        if on_page is not None and on_page(copy.deepcopy(page_records)) is not True:
            raise ValidationError("Page consumer did not acknowledge processing; checkpoint not advanced.")
        for summary in summaries:
            identifier = summary["providerId"]
            if identifier in seen:
                duplicate_count += 1
            else:
                seen.add(identifier)
                records.append(summary)
        hashes.update(page_hashes)
        state.update(nextPage=page + 1, totalPages=total, complete=page == total,
                     seenProviderIds=sorted(seen), identityHashes={str(key): hashes[key] for key in sorted(hashes)})
        if on_checkpoint is not None:
            on_checkpoint(copy.deepcopy(state))
    return {"competitionId": competition_id, "season": season, "kind": kind,
            "records": records, "checkpoint": state, "complete": state["complete"],
            "countsThisRun": len(records), "seenCount": len(seen),
            "duplicateCount": duplicate_count, "requests": request_count,
            "coverage": "Provider listing traversal only; roster completeness and current affiliations are not inferred."}


class _EntityCache:
    def __init__(self, getter):
        self.getter, self.entities = getter, {}

    def get_entity(self, identifier):
        if not valid_id(identifier):
            raise ValidationError("Invalid Wikidata ID.")
        if identifier not in self.entities:
            entity = self.getter(identifier)
            if (not isinstance(entity, dict) or entity.get("id") != identifier
                    or entity.get("type", "item") != "item" or "missing" in entity
                    or entity.get("redirect")):
                raise ValidationError("REVIEW REQUIRED: Wikidata ID is missing, redirected or inconsistent.")
            self.entities[identifier] = entity
        return self.entities[identifier]


def _readable_claim(entity, property_id, cache):
    labels = set()
    for value in claim_values(entity, property_id):
        identifier = value.get("id") if isinstance(value, dict) else None
        labels.add(english_label(cache.get_entity(identifier)))
    return "; ".join(sorted(labels, key=str.casefold))


def _national_classification(entity, cache):
    # Resolve class labels rather than guessing a new national-team Q-number.
    pending = statement_ids(entity, "P31", classification=True)
    visited = set()
    for _ in range(4):
        parents = set()
        for identifier in pending:
            if identifier in visited:
                continue
            if len(visited) >= 30:
                raise ValidationError("REVIEW REQUIRED: national-team classification exceeded its lookup budget.")
            visited.add(identifier)
            item = cache.get_entity(identifier)
            label = normalize_name(english_label(item))
            if label in {"national association football team", "men s national association football team"}:
                return
            parents.update(statement_ids(item, "P279", classification=True))
        pending = sorted(parents)
    raise ValidationError("REVIEW REQUIRED: no verified national association-football-team classification.")


def prepare_wikidata_identity(kind, reference, get_entity):
    """Verify one supplied Q-ID directly; no name search or provider field copying.

    reference needs wikidataId, expectedName and evidence of prior identity review.
    Teams additionally require expectedCountry, countryWikidataId, shortName,
    teamKind and men's/senior evidence. Players require expectedDateOfBirth.
    The injected getter may be the existing paced WikidataClient.get_entity;
    offline tests supply dictionaries. This function never requests on its own.
    """
    if kind not in {"teams", "players"} or not isinstance(reference, dict) or not callable(get_entity):
        raise ValidationError("A team/player reference and explicit entity getter are required.")
    require_text(reference.get("evidence"), "identity review evidence")
    require_text(reference.get("expectedName"), "expectedName")
    cache = _EntityCache(get_entity)
    entity = cache.get_entity(reference.get("wikidataId"))
    label = english_label(entity)
    names = [label] + english_aliases(entity)
    normalizer = club_name if kind == "teams" and reference.get("teamKind") == "club" else normalize_name
    if not any(normalizer(value) == normalizer(reference["expectedName"]) for value in names):
        raise ValidationError("REVIEW REQUIRED: Wikidata English label/aliases do not establish the expected identity.")
    if kind == "players":
        actual_birth = birth_date(entity)
        if reference.get("expectedDateOfBirth") != actual_birth:
            raise ValidationError("REVIEW REQUIRED: exact birth-date identity check failed.")
        record = {"documentId": "wikidata_" + entity["id"], "wikidataId": entity["id"], "name": label,
                  "dateOfBirth": actual_birth, "nationality": checked_citizenship(entity, cache.get_entity),
                  "position": checked_position(entity, cache.get_entity), "source": "Wikidata"}
        validate_player_records({"players": [record]}, max_records=None)
        return record
    if reference.get("gender") != "men" or reference.get("level") != "senior":
        raise ValidationError("REVIEW REQUIRED: independent senior men's team evidence is required.")
    team_kind = reference.get("teamKind")
    if team_kind not in {"club", "national"}:
        raise ValidationError("Explicit club/national classification is required.")
    if other_section(label) or other_section(english_description(entity), description=True):
        raise ValidationError("REVIEW REQUIRED: a women's, youth, reserve or unrelated entity is identified.")
    if team_kind == "club":
        verify_classification(entity, cache)
    else:
        _national_classification(entity, cache)
    expected_country = reference.get("expectedCountry")
    require_text(expected_country, "expectedCountry")
    if expected_country == "England":
        # Existing documented rule: UK alone is not England; require a geographic chain.
        if reference.get("countryWikidataId") != "Q21":
            raise ValidationError("England must retain its separate verified geographic ID Q21.")
        verify_country(entity, expected_country, cache)
    else:
        country_id = reference.get("countryWikidataId")
        country = cache.get_entity(country_id)
        if (normalize_name(english_label(country)) != normalize_name(expected_country)
                or statement_ids(entity, "P17") != [country_id]):
            raise ValidationError("REVIEW REQUIRED: explicit Wikidata country statements are missing or inconsistent.")
    record = {"teamId": "wikidata_" + entity["id"], "wikidataId": entity["id"], "name": label,
              "shortName": reference.get("shortName"), "country": expected_country, "source": "Wikidata"}
    validate_team_records({"teams": [record]})
    return record


def verify_provider_identity(kind, summary, wikidata_record, evidence, *, aliases=(), team_kind=None):
    """Approve only exact, independently reviewed associations; never fuzzy-match.

    evidence records a review supplied by the caller, not proof generated by this
    code. Provider ID remains in a separate mapping, not in the CC0 record.
    """
    require_text(evidence, "independent identity review evidence")
    if kind not in {"teams", "players"} or not isinstance(summary, dict) or not isinstance(wikidata_record, dict):
        raise ValidationError("Both provider and Wikidata identity records are required.")
    if not isinstance(aliases, (tuple, list)) or any(not isinstance(value, str) or not value.strip() for value in aliases):
        raise ValidationError("Aliases must be independently reviewed name strings.")
    _validate_records(kind, [wikidata_record])
    provider_id = positive_id(summary.get("providerId"))
    name = summary.get("name")
    require_text(name, "provider name")
    normalizer = club_name if kind == "teams" and team_kind == "club" else normalize_name
    if not any(normalizer(name) == normalizer(value) for value in [wikidata_record["name"]] + list(aliases)):
        raise ValidationError("REVIEW REQUIRED: provider name does not match the reviewed Wikidata identity.")
    if kind == "players":
        if summary.get("dateOfBirth") != wikidata_record["dateOfBirth"]:
            raise ValidationError("REVIEW REQUIRED: provider/Wikidata exact birth dates disagree or are missing.")
        nationality = summary.get("nationality")
        if not isinstance(nationality, str) or normalize_name(nationality) not in {
                normalize_name(country.strip()) for country in wikidata_record["nationality"].split(";")}:
            raise ValidationError("REVIEW REQUIRED: nationality information is missing or inconsistent.")
    else:
        if team_kind not in {"club", "national"} or type(summary.get("national")) is not bool:
            raise ValidationError("REVIEW REQUIRED: explicit provider/Wikidata team-kind evidence is required.")
        if summary["national"] != (team_kind == "national") or other_section(name):
            raise ValidationError("REVIEW REQUIRED: team-kind/section identity mismatch.")
        if not isinstance(summary.get("country"), str) or normalize_name(summary["country"]) != normalize_name(wikidata_record["country"]):
            raise ValidationError("REVIEW REQUIRED: provider/Wikidata country differs; review the distinction explicitly.")
    return {"provider": "API-Football", "providerId": provider_id, "kind": kind,
            "documentId": "wikidata_" + wikidata_record["wikidataId"],
            "status": "verified", "evidence": evidence,
            **({"teamKind": team_kind} if kind == "teams" else {})}


def verified_mapping(entries, kind):
    if kind not in {"teams", "players"} or not isinstance(entries, list):
        raise ValidationError("An explicit team/player mapping registry is required.")
    mapping, seen = {}, set()
    for entry in entries:
        if (not isinstance(entry, dict) or entry.get("provider") != "API-Football"
                or entry.get("kind") != kind or entry.get("status") != "verified"):
            raise ValidationError("REVIEW REQUIRED: every mapping must have reviewed evidence and verified status.")
        require_text(entry.get("evidence"), "mapping evidence")
        identifier = positive_id(entry.get("providerId"))
        document_id = entry.get("documentId")
        if (not isinstance(document_id, str) or not re.fullmatch(r"wikidata_Q[1-9][0-9]*", document_id)
                or identifier in mapping or document_id in seen):
            raise ValidationError("Duplicate, conflicting or invalid identity mapping.")
        if kind == "teams" and entry.get("teamKind") not in {"club", "national"}:
            raise ValidationError("A verified team mapping must distinguish club and national team.")
        mapping[identifier] = document_id
        seen.add(document_id)
    return mapping


def _validate_records(kind, records):
    if kind not in {"teams", "players"} or not isinstance(records, list):
        raise ValidationError("A prepared team/player list is required.")
    fields = TEAM_FIELDS if kind == "teams" else PLAYER_RECORD_FIELDS
    if any(not isinstance(record, dict) or set(record) != fields for record in records):
        raise ValidationError("Only exact Wikidata managed fields and document-ID metadata are accepted.")
    try:
        if kind == "teams":
            teams = validate_team_records({"teams": records})
            return [(row["teamId"], row) for row in teams]
        return validate_player_records({"players": records}, max_records=None)
    except ValueError as error:
        raise ValidationError(str(error)) from None


def build_sync_plan(kind, records, existing):
    """Validate the entire CC0 set before producing field-only, read-only plans."""
    prepared = _validate_records(kind, records)
    if not isinstance(existing, dict):
        raise ValidationError("Existing snapshots must be an explicit document-ID dictionary.")
    plans, counts = [], {"CREATE": 0, "UPDATE": 0, "NO CHANGE": 0}
    for document_id, desired in prepared:
        current = existing.get(document_id)
        if current is not None and not isinstance(current, dict):
            raise ValidationError("Existing document snapshot must be an object or null.")
        managed = None if current is None else {key: current.get(key) for key in desired}
        operation = "CREATE" if current is None else "NO CHANGE" if managed == desired else "UPDATE"
        changes = [key for key in desired if current is None or key not in current or current[key] != desired[key]]
        counts[operation] += 1
        plans.append({"collection": kind, "documentId": document_id, "operation": operation,
                      "data": copy.deepcopy(desired), "changedFields": changes,
                      "expectedHash": None if current is None else fingerprint(current),
                      "proposedHash": fingerprint(desired)})
    return {"plans": plans, "counts": counts, "writesPerformed": 0,
            "notice": "Preview only. Existing controlled importers remain unchanged; no production writes were issued."}


def prepare_discovery_batch(discovery, reviewed_references, get_entity, existing):
    """Join discovered provider IDs to explicit reviewed Q-ID references and plan.

    Unknown references are reported, never guessed through a name search. All
    successful stored fields come from Wikidata (shortName remains application
    metadata). Failed records are excluded; nothing is written even when every
    record passes. Count labels distinguish this tranche from historical pages.
    """
    if (not isinstance(discovery, dict) or discovery.get("kind") not in {"teams", "players"}
            or not isinstance(discovery.get("records"), list) or not isinstance(reviewed_references, dict)):
        raise ValidationError("A discovery tranche and explicit reviewed-reference registry are required.")
    if any(type(identifier) is not int or identifier <= 0 or not isinstance(reference, dict)
           for identifier, reference in reviewed_references.items()):
        raise ValidationError("Reviewed references must map numeric provider IDs to reference objects.")
    kind, cache = discovery["kind"], _EntityCache(get_entity)
    prepared, mappings, statuses, seen_provider, seen_wikidata, ambiguous = [], [], [], set(), set(), set()
    for summary in discovery["records"]:
        if not isinstance(summary, dict):
            raise ValidationError("Invalid discovery identity summary.")
        provider_id = positive_id(summary.get("providerId"))
        if provider_id in seen_provider:
            raise ValidationError("Duplicate provider identity in the discovery tranche.")
        seen_provider.add(provider_id)
        reference = reviewed_references.get(provider_id)
        if reference is None:
            statuses.append({"providerId": provider_id, "status": "REVIEW REQUIRED",
                             "reason": "No independently reviewed Wikidata association; no identity was guessed."})
            continue
        try:
            record = prepare_wikidata_identity(kind, reference, cache.get_entity)
            item = cache.get_entity(record["wikidataId"])
            mapping = verify_provider_identity(kind, summary, record, reference["evidence"],
                aliases=english_aliases(item), team_kind=reference.get("teamKind"))
            if mapping["documentId"] in seen_wikidata:
                ambiguous.add(mapping["documentId"])
                raise ValidationError("Multiple provider identities resolve to one Wikidata identity; review the mapping.")
        except ValueError:
            # Do not echo provider/user-controlled values or unfiltered errors.
            statuses.append({"providerId": provider_id, "status": "REVIEW REQUIRED",
                             "reason": "Wikidata identity, country, classification or provider association did not validate."})
            continue
        seen_wikidata.add(mapping["documentId"])
        prepared.append(record)
        mappings.append(mapping)
        statuses.append({"providerId": provider_id, "documentId": mapping["documentId"], "status": "VERIFIED"})
    # A conflict invalidates the previously encountered association too; never
    # keep the first candidate merely because it was processed first.
    prepared = [record for record in prepared if "wikidata_" + record["wikidataId"] not in ambiguous]
    mappings = [mapping for mapping in mappings if mapping["documentId"] not in ambiguous]
    for status in statuses:
        if status.get("documentId") in ambiguous:
            status.update(status="REVIEW REQUIRED", reason="Conflicting provider associations for one Wikidata identity.")
    plan = build_sync_plan(kind, prepared, existing)
    return {"records": prepared, "mappings": mappings, "statuses": statuses, "syncPlan": plan,
            "discoveredThisRun": len(seen_provider), "validatedThisRun": len(prepared),
            "reviewRequiredThisRun": len(seen_provider) - len(prepared), "writesPerformed": 0,
            "coverage": "Validated records in this discovery tranche only; no current club affiliation or full-roster count inferred."}


def sync_checkpoint(plan, readback):
    """Acknowledge ONLY values actually present in caller-supplied read-back.

    This does not perform writes or prove that a supplied snapshot came from a
    server. A later authorized importer must read server snapshots and validate
    transaction versions, not trust a checkpoint as a permission or write result.
    """
    if not isinstance(plan, dict) or not isinstance(plan.get("plans"), list) or not isinstance(readback, dict):
        raise ValidationError("A sync plan and explicit read-back snapshots are required.")
    verified = []
    for item in plan["plans"]:
        document_id, desired = item["documentId"], item["data"]
        current = readback.get(document_id)
        if not isinstance(current, dict) or any(key not in current or current[key] != value for key, value in desired.items()):
            raise ValidationError("Read-back did not confirm every intended field; checkpoint not acknowledged.")
        verified.append({"documentId": document_id, "managedHash": fingerprint(desired)})
    return {"version": 1, "verified": verified, "verifiedCount": len(verified),
            "writesPerformed": 0}


def _validated_plan(plan):
    if (not isinstance(plan, dict) or not isinstance(plan.get("plans"), list)
            or len(plan["plans"]) > 100):
        raise ValidationError("A single atomic sync plan accepts at most 100 records; preview remaining chunks separately.")
    seen, collections, totals = set(), set(), {"CREATE": 0, "UPDATE": 0, "NO CHANGE": 0}
    entries = copy.deepcopy(plan["plans"])
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValidationError("Every sync operation must be an object.")
        kind, identifier, data, operation = (entry.get(field) for field in ("collection", "documentId", "data", "operation"))
        if not isinstance(kind, str) or kind not in {"teams", "players"} or not isinstance(data, dict):
            raise ValidationError("Only exact Wikidata team/player document plans may be applied.")
        if kind == "players" and set(data) != set(PLAYER_FIELDS):
            raise ValidationError("Player write data must contain exactly the six managed Wikidata fields.")
        record = dict(data, documentId=identifier) if kind == "players" else data
        checked = _validate_records(kind, [record])
        if checked[0][0] != identifier or (kind, identifier) in seen:
            raise ValidationError("Duplicate or inconsistent sync target ID.")
        if (not isinstance(operation, str) or operation not in totals or entry.get("proposedHash") != fingerprint(data)
                or (operation == "CREATE" and entry.get("expectedHash") is not None)
                or (operation != "CREATE" and (not isinstance(entry.get("expectedHash"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["expectedHash"])))):
            raise ValidationError("Sync operation or comparison digest is invalid; produce a fresh preview.")
        seen.add((kind, identifier))
        collections.add(kind)
        totals[operation] += 1
    if len(collections) > 1:
        raise ValidationError("Preview teams and players separately for an understandable atomic batch.")
    return entries, totals


def apply_sync_plan(plan, store, *, apply=False, confirm=None):
    """Explicitly opt-in, atomic CC0-only import through an injected store.

    store.transaction(callback) must commit every queued set atomically, read all
    documents before writing, and enforce Firestore document-version checks.
    No store method is called for dry runs, cancellation or NO CHANGE plans.
    Real Firebase access is confined to the separate manual CLI adapter.
    """
    entries, totals = _validated_plan(plan)
    if type(apply) is not bool:
        raise ValidationError("apply must be an explicit boolean.")
    counts = {"CREATED": 0, "UPDATED": 0, "SKIPPED": totals["NO CHANGE"], "FAILED": 0,
              "VERIFIED": 0, "writesPerformed": 0}
    if not apply:
        return dict(counts, status="DRY RUN ONLY")
    if totals["CREATE"] + totals["UPDATE"] == 0:
        return dict(counts, status="NO CHANGE")
    try:
        answer = confirm("Type exactly YES to apply this reviewed Wikidata batch: ") if callable(confirm) else None
    except (EOFError, KeyboardInterrupt):
        answer = None
    if answer != "YES":
        return dict(counts, status="CANCELLED")

    def commit(transaction):
        # Recheck every target, including skipped records, before any queued set.
        for entry in entries:
            current = transaction.read(entry["collection"], entry["documentId"])
            if current is not None and not isinstance(current, dict):
                raise ValidationError("Server snapshot must be an object or missing document.")
            actual_hash = None if current is None else fingerprint(current)
            if actual_hash != entry["expectedHash"]:
                raise ValidationError("CONFLICT: a document changed since preview; no batch writes may be committed.")
            managed = None if current is None else {key: current.get(key) for key in entry["data"]}
            expected_operation = "CREATE" if current is None else "NO CHANGE" if managed == entry["data"] else "UPDATE"
            if expected_operation != entry["operation"]:
                raise ValidationError("CONFLICT: operation no longer matches the preview.")
        for entry in entries:
            if entry["operation"] != "NO CHANGE":
                transaction.set(entry["collection"], entry["documentId"], entry["data"], merge=True)

    store.transaction(commit)
    counts.update(CREATED=totals["CREATE"], UPDATED=totals["UPDATE"],
                  writesPerformed=totals["CREATE"] + totals["UPDATE"])
    # A committed transaction is not undone if a later read fails. Report that
    # distinction explicitly; never retry the write automatically.
    for entry in entries:
        try:
            current = store.read(entry["collection"], entry["documentId"])
            matches = isinstance(current, dict) and all(key in current and current[key] == value for key, value in entry["data"].items())
        except Exception:
            matches = False
        counts["VERIFIED" if matches else "FAILED"] += 1
    return dict(counts, status="SUCCESS" if counts["FAILED"] == 0 else "COMMITTED; READ-BACK REVIEW REQUIRED")

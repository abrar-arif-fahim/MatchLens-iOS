"""Offline source-preserving quality review. No database or network operations."""

import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

from catalog_quality import position_issue, display_position
from prepare_multiple_players import save_json_atomic, claim_values, english_label


def quality_report(records, entities):
    reviews = []
    for row in records:
        issue = position_issue(row["position"])
        if not issue: continue
        claims = []
        try:
            for value in claim_values(entities[row["wikidataId"]], "P413"):
                identifier = value["id"]; target = entities.get(identifier, {})
                try: label = english_label(target)
                except ValueError: label = None
                claims.append({"wikidataId": identifier, "label": label,
                               "description": target.get("descriptions", {}).get("en", {}).get("value")})
        except (ValueError, KeyError, TypeError):
            claims = []
        reviews.append({"documentId": row["documentId"], "name": row["name"],
                        "rawPosition": row["position"], "property": "P413", "sourceClaims": claims,
                        "displayPosition": display_position(row["position"]), "reason": issue,
                        "proposedStoredCorrection": None, "correctionImportReady": False,
                        "source": "Wikidata", "license": "CC0-1.0"})
    return {"reviewedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "recordsChecked": len(records), "positionReviews": reviews,
            "nationalityMeaning": "Original Wikidata P27 citizenship claims, not independently verified sporting nationality.",
            "correctionWritesReady": 0,
            "notice": "Source fields and production documents are unchanged. Null proposed corrections mean no verified replacement; they are not import payloads."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).parent / "output/catalog/players_prepared.json")
    parser.add_argument("--cache", type=Path, default=Path(__file__).resolve().parent.parent / ".build/catalog_entity_cache.json")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "output/catalog_expansion/quality_review.json")
    args = parser.parse_args(argv)
    try:
        # Structural validation only: the purpose of this audit is to report
        # source values that the newer import-quality policy holds for review.
        from football_identity_sync import _validate_records
        value = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict) or set(value) != {"players"}: raise ValueError()
        rows = value["players"]; _validate_records("players", rows)
        entities = json.loads(args.cache.read_text(encoding="utf-8")) if args.cache.exists() else {}
        report = quality_report(rows, entities)
        save_json_atomic(args.output, report)
        print("Checked", len(rows), "players; position reviews:", len(report["positionReviews"]), "; verified stored corrections: 0. No writes or requests.")
        return 0
    except (ValueError, OSError, TypeError):
        print("Quality audit failed: check local input and cache. No database changes.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Read-only catalog preview and CREATE-only chunks. Never applies imports."""

import argparse
import json
import re
import sys
from pathlib import Path
from datetime import datetime, timezone

from football_identity_sync import _validate_records, build_sync_plan
from prepare_multiple_players import save_json_atomic
from sync_wikidata_identities import check_firebase_configuration, get_firestore_client, FirestoreIdentityStore, PreviewError
from validate_match_schema import ValidationError, reject_duplicate_fields
from catalog_quality import position_issue


def load_batches(folder):
    result = {}
    for kind in ("teams", "players"):
        value = json.loads((Path(folder) / (kind + "_prepared.json")).read_text(encoding="utf-8-sig"), object_pairs_hook=reject_duplicate_fields)
        if not isinstance(value, dict) or set(value) != {kind}:
            raise ValidationError("Each file needs exactly its teams/players array.")
        rows = value[kind]
        _validate_records(kind, rows)
        if kind == "players" and any(position_issue(row["position"]) for row in rows):
            raise ValidationError("Questionable player positions must be reviewed before preparing imports.")
        result[kind] = rows
    return result


def save_creation_chunks(output, kind, records, plan):
    """Existing server records are excluded, including any proposed UPDATE."""
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    allowed = {row["documentId"] for row in plan["plans"] if row["operation"] == "CREATE"}
    rows = [row for row in records if "wikidata_" + row["wikidataId"] in allowed]
    paths = []
    # Only remove files owned by this generator, inside this dedicated folder.
    for path in output.glob(kind + "_create_*.json"):
        if re.fullmatch(kind + r"_create_[0-9]{3}\.json", path.name) and path.resolve().parent == output.resolve():
            path.unlink()
    for offset in range(0, len(rows), 100):
        path = output / f"{kind}_create_{offset // 100 + 1:03}.json"
        save_json_atomic(path, {kind: rows[offset:offset + 100]})
        paths.append(path.as_posix())
    return paths


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", type=Path, default=Path(__file__).parent / "output/catalog_expansion")
    parser.add_argument("--preview", action="store_true", help="Enable Firestore reads only; no write functionality exists here.")
    args = parser.parse_args(argv)
    try:
        batches = load_batches(args.input)  # Validate BOTH collections before any Firebase request.
        if not args.preview:
            print("Local batches valid. Use --preview for explicit Firestore reads; no writes.")
            return 0
        project = check_firebase_configuration(); db = get_firestore_client()
        if db.project != project: raise ValidationError("Firestore project mismatch; no document reads made.")
        report = {"checkedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                  "projectVerified": True, "writesPerformed": 0, "collections": {}}
        plans = {}
        for kind, records in batches.items():
            ids = ["wikidata_" + row["wikidataId"] for row in records]
            store = FirestoreIdentityStore(db, kind, ids)
            existing = {key: store.read(kind, key) for key in ids}
            plans[kind] = build_sync_plan(kind, records, existing)
        # Publish files only after all reads succeed, never a partial preview.
        for kind, plan in plans.items():
            paths = save_creation_chunks(args.input / "imports", kind, batches[kind], plan)
            report["collections"][kind] = {"counts": plan["counts"], "createFiles": paths,
                "operations": [{key: row[key] for key in ("documentId", "operation", "changedFields")} for row in plan["plans"]]}
            print(kind.upper(), plan["counts"])
            for path in paths: print("Approval batch:", path)
        save_json_atomic(args.input / "firestore_preview.json", report)
        print("DRY RUN ONLY — No changes made to Firestore")
        return 0
    except FileNotFoundError:
        print("INPUT FILE MISSING: check the prepared batch folder. No writes were requested.")
        return 1
    except json.JSONDecodeError as error:
        print(f"INVALID JSON: line {error.lineno}, column {error.colno}; raw input hidden. No writes were requested.")
        return 1
    except (ValidationError, PreviewError) as error:
        print("PREVIEW VALIDATION FAILED:", str(error))
        print("No writes were requested; prior preview files must not be treated as fresh.")
        return 1
    except KeyboardInterrupt:
        print("CANCELLED: no database writes were requested; run a fresh preview.")
        return 1
    except Exception as error:
        print("PREVIEW FAILED:", type(error).__name__, "— check validation, credentials, permissions or connectivity. Private error details hidden.")
        print("No writes were requested. Prior preview files must not be treated as fresh.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

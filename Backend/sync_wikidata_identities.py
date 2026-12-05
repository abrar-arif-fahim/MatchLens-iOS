"""Manually preview/apply one atomic batch of at most 100 CC0 identity records.

Default: server reads only. --apply additionally requires typing exactly YES.
No provider feeds, mappings, memberships, photographs or statistics are accepted.
"""

import argparse
import json
from pathlib import Path

from firebase_admin import firestore
from firebase_admin.exceptions import FirebaseError
from google.api_core.exceptions import Aborted, GoogleAPICallError, PermissionDenied, Unauthenticated
from google.auth.exceptions import GoogleAuthError

from football_identity_sync import _validate_records, apply_sync_plan, build_sync_plan
from import_multiple_players import MISSING, display_value
from preview_multiple_teams import get_firestore_client
from validate_match_schema import ValidationError, reject_duplicate_fields


class FirestoreIdentityStore:
    """Narrow Admin adapter: only the prepared target IDs are reachable."""

    def __init__(self, db, collection, identifiers):
        self.db, self.collection, self.identifiers = db, collection, set(identifiers)
        self.versions = {}

    def reference(self, collection, identifier):
        if collection != self.collection or identifier not in self.identifiers:
            raise ValidationError("Access is outside the validated identity batch.")
        return self.db.collection(collection).document(identifier)

    def read(self, collection, identifier):
        snapshot = self.reference(collection, identifier).get(timeout=20, retry=None)
        # Full version timestamps detect unrelated-field edits as conflicts too.
        if snapshot.exists and snapshot.update_time is None:
            raise ValidationError("Could not verify an existing document version.")
        self.versions.setdefault(identifier, (snapshot.exists, snapshot.update_time))
        return snapshot.to_dict() if snapshot.exists else None

    def transaction(self, callback):
        store = self

        class Adapter:
            def __init__(self, active):
                self.active, self.has_writes = active, False

            def read(self, collection, identifier):
                if self.has_writes:
                    raise ValidationError("Transaction must perform every read before any write.")
                snapshot = store.reference(collection, identifier).get(transaction=self.active, timeout=20, retry=None)
                expected = store.versions.get(identifier)
                if expected is None or expected != (snapshot.exists, snapshot.update_time):
                    raise ValidationError("CONFLICT: document version changed after preview; import cancelled.")
                return snapshot.to_dict() if snapshot.exists else None

            def set(self, collection, identifier, data, *, merge):
                if merge is not True:
                    raise ValidationError("Identity updates must preserve unrelated existing fields.")
                self.has_writes = True
                self.active.set(store.reference(collection, identifier), data, merge=True)

        @firestore.transactional
        def commit(active):
            callback(Adapter(active))

        # Do not silently repeat confirmation against a changed document version.
        commit(self.db.transaction(max_attempts=1))


def load_records(path, kind):
    with Path(path).open(encoding="utf-8-sig") as handle:
        data = json.load(handle, object_pairs_hook=reject_duplicate_fields)
    if not isinstance(data, dict) or set(data) != {kind}:
        raise ValidationError("Input must contain only the selected teams or players array.")
    records = data[kind]
    if not isinstance(records, list) or not 1 <= len(records) <= 100:
        raise ValidationError("Use one atomic input chunk with 1 to 100 prepared Wikidata records.")
    _validate_records(kind, records)
    return records


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--kind", choices=("teams", "players"), required=True)
    parser.add_argument("--input", required=True, help="Prepared Wikidata-only JSON, not provider responses.")
    parser.add_argument("--apply", action="store_true", help="Require exact YES confirmation before an atomic write.")
    args = parser.parse_args(argv)
    attempting_write = False
    try:
        records = load_records(args.input, args.kind)  # Validate everything before credentials/Firestore.
        identifiers = [row["teamId"] if args.kind == "teams" else row["documentId"] for row in records]
        store = FirestoreIdentityStore(get_firestore_client(), args.kind, identifiers)
        current = {identifier: store.read(args.kind, identifier) for identifier in identifiers}
        plan = build_sync_plan(args.kind, records, current)
        for item in plan["plans"]:
            print(f"{item['operation']:9} {item['collection']}/{item['documentId']}")
            previous = current.get(item["documentId"]) or {}
            for field in item["changedFields"]:
                print(f"  {field}: {display_value(previous.get(field, MISSING))} -> {display_value(item['data'][field])}")
        print("Summary: " + " | ".join(f"{key}: {value}" for key, value in plan["counts"].items()))

        def confirm(prompt):
            nonlocal attempting_write
            answer = input(prompt)
            attempting_write = answer == "YES"
            return answer

        result = apply_sync_plan(plan, store, apply=args.apply, confirm=confirm)
        print(result["status"])
        print(" | ".join(f"{key}: {result[key]}" for key in ("CREATED", "UPDATED", "SKIPPED", "FAILED", "VERIFIED")))
        if not args.apply:
            print("DRY RUN ONLY — No changes made to Firestore")
        elif result["status"] in {"CANCELLED", "NO CHANGE"}:
            print("No writes were issued.")
        return 1 if result["FAILED"] else 0
    except (OSError, UnicodeError, ValueError):
        print("FAILED: invalid input, missing credentials or changed data; review the prepared batch and run a fresh preview.")
    except (PermissionDenied, Unauthenticated, GoogleAuthError):
        print("FAILED: Firebase authentication or permission check failed. Credentials were not displayed.")
    except (GoogleAPICallError, FirebaseError, Aborted):
        print("FAILED: Firestore request failed or the transaction was aborted.")
    except KeyboardInterrupt:
        print("CANCELLED: identity sync interrupted.")
    if attempting_write:
        print("Write outcome may be unconfirmed. Re-read with a new dry run; do not assume nothing was committed.")
    else:
        print("No writes were requested.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Manually preview/apply one atomic batch of at most 100 CC0 identity records.

Default: server reads only. --apply additionally requires typing exactly YES.
No provider feeds, mappings, memberships, photographs or statistics are accepted.
"""

import argparse
import json
import os
import plistlib
import re
import hashlib
import sys
from pathlib import Path

from firebase_admin import firestore
from firebase_admin.exceptions import FirebaseError
from google.api_core.exceptions import Aborted, GoogleAPICallError, PermissionDenied, Unauthenticated
from google.auth.exceptions import GoogleAuthError

from football_identity_sync import _validate_records, apply_sync_plan, build_sync_plan
from import_multiple_players import MISSING, display_value
from preview_multiple_teams import get_firestore_client, PreviewError
from validate_match_schema import ValidationError, reject_duplicate_fields


class CredentialConfigurationError(ValidationError):
    pass


class ProjectMismatchError(ValidationError):
    pass


def check_firebase_configuration():
    """Check only private credential metadata; never display keys or file contents."""
    root = Path(__file__).resolve().parent.parent
    try:
        expected = plistlib.loads((root / "GoogleService-Info.plist").read_bytes()).get("PROJECT_ID")
    except (OSError, ValueError, plistlib.InvalidFileException):
        raise ProjectMismatchError("Expected Firebase project could not be read from the existing iOS configuration.") from None
    if not isinstance(expected, str) or not re.fullmatch(r"[a-z][a-z0-9-]{4,62}", expected):
        raise ProjectMismatchError("The iOS Firebase project identifier is missing or invalid.")
    location = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not location:
        raise CredentialConfigurationError("GOOGLE_APPLICATION_CREDENTIALS is not set in this terminal. Set it to your existing service-account JSON outside the repository.")
    path = Path(location)
    if not path.is_file():
        raise CredentialConfigurationError("GOOGLE_APPLICATION_CREDENTIALS points to a missing file. The credential path was not displayed.")
    if path.suffix.casefold() == ".plist":
        raise CredentialConfigurationError("GoogleService-Info.plist configures the iOS client only. Python requires your existing Admin service-account JSON outside the repository.")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError):
        raise CredentialConfigurationError("The configured credentials file is unreadable or is not valid JSON. Its contents were not displayed.") from None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise CredentialConfigurationError("The configured file is not a Firebase Admin service-account credential. Do not use the iOS client plist here.")
    if data.get("project_id") != expected:
        raise ProjectMismatchError("The credential project differs from the iOS Firebase project. No Firestore requests were made.")
    return expected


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
    if kind == "players":
        from catalog_quality import position_issue, nationality_issue
        for record in records:
            if position_issue(record["position"]):
                raise ValidationError("Player position requires source review: wikidata_" + record["wikidataId"] + ". No guessed replacement is accepted.")
            if nationality_issue(record["nationality"]):
                # Previously prepared payloads must not restore a reviewed bad
                # source value after a manual correction has been approved.
                raise ValidationError("Player citizenship requires source review: wikidata_" + record["wikidataId"] + ". Known non-country labels cannot be imported.")
    return records


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--kind", choices=("teams", "players"), required=True)
    parser.add_argument("--input", required=True, help="Prepared Wikidata-only JSON, not provider responses.")
    parser.add_argument("--apply", action="store_true", help="Require exact YES confirmation before an atomic write.")
    args = parser.parse_args(argv)
    attempting_write = False
    stage = "input"
    try:
        source_hash = hashlib.sha256(Path(args.input).read_bytes()).digest()
        records = load_records(args.input, args.kind)  # Validate everything before credentials/Firestore.
        if hashlib.sha256(Path(args.input).read_bytes()).digest() != source_hash:
            raise ValidationError("Input changed while being read; prepare a new preview.")
        print(f"INPUT VALID: {len(records)} unique {args.kind}; exact Wikidata fields. Season relationships are not imported.")
        stage = "credentials"
        expected_project = check_firebase_configuration()
        identifiers = [row["teamId"] if args.kind == "teams" else row["documentId"] for row in records]
        db = get_firestore_client()
        if db.project != expected_project:
            raise ProjectMismatchError("The initialized Firestore client targets a different project. No document requests were made.")
        print("FIREBASE PROJECT VERIFIED: credential, iOS configuration and client agree.")
        store = FirestoreIdentityStore(db, args.kind, identifiers)
        stage = "Firestore preview"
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
            if answer == "YES" and hashlib.sha256(Path(args.input).read_bytes()).digest() != source_hash:
                raise ValidationError("Input file changed since preview; no write was requested. Run a fresh preview.")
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
    except FileNotFoundError:
        print("INPUT FILE MISSING: check --input. Files under .build are local-only and are not transferred by Git.")
    except json.JSONDecodeError as error:
        print(f"INVALID INPUT JSON: line {error.lineno}, column {error.colno}. Raw input was not displayed.")
    except ProjectMismatchError as error:
        print("PROJECT CHECK FAILED: " + str(error))
    except CredentialConfigurationError as error:
        print("CREDENTIAL CONFIGURATION FAILED: " + str(error))
    except (ValidationError, PreviewError) as error:
        print("VALIDATION/CONFLICT: " + str(error))
    except UnicodeError:
        print("INPUT ENCODING FAILED: use valid UTF-8 JSON.")
    except OSError:
        print(f"I/O FAILED during {stage}. Check the file/network permissions; private details were hidden.")
    except PermissionDenied:
        print("FIRESTORE PERMISSION DENIED: check Admin IAM access to the verified project. Client security rules were not changed.")
    except (Unauthenticated, GoogleAuthError):
        print("FIREBASE AUTHENTICATION FAILED: the existing credential could not authenticate or refresh. No key details were displayed.")
    except Aborted:
        print("CONFLICT: Firestore aborted the transaction. Run a fresh preview; no automatic retry was made.")
    except (GoogleAPICallError, FirebaseError) as error:
        print(f"FIRESTORE REQUEST FAILED: {type(error).__name__} during {stage}. Raw server details were hidden.")
    except ValueError:
        print(f"CONFIGURATION FAILED during {stage}; check credentials and SDK configuration. Raw details were hidden.")
    except KeyboardInterrupt:
        print("CANCELLED: identity sync interrupted.")
    if attempting_write:
        print("Write outcome may be unconfirmed. Re-read with a new dry run; do not assume nothing was committed.")
    else:
        print("No writes were requested.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

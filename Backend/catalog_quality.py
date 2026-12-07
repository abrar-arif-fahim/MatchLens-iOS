"""Conservative public display and import checks; raw source facts stay intact."""

from prepare_multiple_players import claim_values, english_label, normalize_name
from validate_match_schema import ValidationError


# Explicit modern position vocabulary. Unfamiliar/historical terms need review,
# rather than being silently converted into a different football role.
POSITIONS = {"forward", "striker", "centre forward", "center forward", "winger",
             "midfielder", "attacking midfielder", "defensive midfielder",
             "central midfielder", "defender", "centre back", "center back",
             "full back", "left back", "right back", "wing back", "goalkeeper",
             "second striker", "sweeper", "left winger", "right winger"}


def nationality_issue(value):
    # Reviewed non-country label: Q4261268 is a bryozoan genus. This protects
    # old prepared files; positive entity-type checks remain the producer guard.
    if not isinstance(value, str) or not value.strip():
        return "Missing citizenship claim."
    if any(normalize_name(part) == "canda" for part in value.split(";")):
        return "Known non-country citizenship label Canda requires source review. No replacement was guessed."
    return None


def position_issue(value):
    if not isinstance(value, str) or not value.strip():
        return "Missing position; no replacement was invented."
    terms = [normalize_name(part) for part in value.split(";")]
    if any(term.isdecimal() for term in terms):
        return "Numeric P413 value does not establish a football position; no replacement was invented."
    if any(term in {"wing half", "centerhalf", "centre half"} for term in terms):
        return "Historical/ambiguous source position needs review before modern-role display."
    if any(term not in POSITIONS for term in terms):
        return "Unfamiliar position outside the reviewed vocabulary; not assumed incorrect, but held for manual review."
    return None


def checked_position(entity, get_entity):
    """Check every selected P413 value before accepting the source labels."""
    labels = set()
    for value in claim_values(entity, "P413"):
        identifier = value.get("id") if isinstance(value, dict) else None
        target = get_entity(identifier)
        label = english_label(target)
        issue = position_issue(label)
        if issue:
            raise ValidationError("REVIEW REQUIRED: P413 " + str(identifier) + ": " + issue)
        labels.add(label)
    return "; ".join(sorted(labels, key=str.casefold))


def display_position(value):
    return "Position unavailable — source review required" if position_issue(value) else value


def checked_country_claims(entity, property_id, get_entity):
    """P27/P17 must point to a country entity, never just any readable label.

    Country/constituent/historical-country claims remain source claims, not proof
    of current legal citizenship or sporting eligibility. No name is guessed.
    """
    from discover_team_ids import statement_ids
    labels = set()
    for value in claim_values(entity, property_id):
        identifier = value.get("id") if isinstance(value, dict) else None
        target = get_entity(identifier)
        # Bound taxonomy traversal so incomplete source data cannot trigger an
        # unlimited chain of requests. Unresolved classifications need review.
        pending = statement_ids(target, "P31", classification=True)
        seen = set(); country = False
        for depth in range(5):
            parents = set()
            for key in pending:
                if key in seen: continue
                if len(seen) >= 40: raise ValidationError(property_id + " country classification budget exceeded; review required.")
                seen.add(key); item = get_entity(key)
                if normalize_name(english_label(item)) in {"country", "sovereign state", "historical country", "constituent country", "country of the united kingdom"}:
                    country = True; break
                parents.update(statement_ids(item, "P279", classification=True))
            if country: break
            pending = sorted(parents)
        if not country:
            raise ValidationError("REVIEW REQUIRED: " + property_id + " " + str(identifier) + " is not a verified country entity. No replacement was invented.")
        labels.add(english_label(target))
    if not labels:
        raise ValidationError(property_id + " has no usable country claims; review required.")
    return "; ".join(sorted(labels, key=str.casefold))


def checked_citizenship(entity, get_entity):
    return checked_country_claims(entity, "P27", get_entity)

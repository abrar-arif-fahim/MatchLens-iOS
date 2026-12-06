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

"""Carry review history forward and detect repeats supported only by old material."""
from datetime import datetime


def history_context(history):
    return [
        {
            "id": item["id"], "state": item["state"], "title": item.get("title", ""),
            "material_ids": item.get("material_ids", []),
            "after_text": " ".join((item.get("after_text") or "").split())[:180],
            "decision_note": (item.get("decision_note") or "")[:500],
        }
        for item in history
    ]


def _norm(text):
    return "".join(char for char in text.casefold() if char.isalnum())


def _same_passage(left, right):
    if not left or not right:
        return False
    return left == right or (min(len(left), len(right)) >= 12 and (left in right or right in left))


def _proposal_day(item):
    value = item.get("created_at") or ""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).astimezone().date().isoformat()
    except ValueError:
        return value[:10]


def is_repeat(proposal, history, materials, persona):
    after = _norm(proposal["after_text"])
    if len(after) >= 8 and after in _norm(persona):
        return True
    title = _norm(proposal["title"])
    excerpt = _norm(proposal["before_excerpt"])
    references = set(proposal["material_ids"])
    for earlier in history:
        old_after = _norm(earlier.get("after_text", ""))
        if after and after == old_after:
            return True
        same_title = bool(title and title == _norm(earlier.get("title", "")))
        same_target = _same_passage(excerpt, old_after) or _same_passage(
            excerpt, _norm(earlier.get("before_excerpt", ""))
        )
        if not (same_title or same_target):
            continue

        old_refs = set(earlier.get("material_ids", ()))
        shared = len(references & old_refs)
        if not shared or shared * 2 < len(references):
            continue
        previous_day = _proposal_day(earlier)
        if any(ref in materials and materials[ref].day > previous_day for ref in references - old_refs):
            continue
        return True
    return False

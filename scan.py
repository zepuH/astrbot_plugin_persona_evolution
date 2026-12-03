"""Collect source material and run the two stages of a scan."""
from collections import Counter, defaultdict, deque
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from .collectors import companion_source, memory_source
from .evolution.novelty import history_context, is_repeat
from .evolution.proposer import propose
from .evolution.reflection import EXCERPT_LENGTH, reflect
from .models import Material, now_utc, scan_hash, text_hash


REVIEW_LIMIT = 6
PERSONAL_MEMORY_TYPES = {"persona_life", "self_action", "important_event", "relationship_phase_summary"}
PERSONAL_TOPICS = (
    "喜欢", "偏爱", "好奇", "想读", "读到", "读书", "创作", "写作", "想画", "画画", "审美",
    "心情", "失落", "害羞", "心动", "开心", "在意", "想念", "想起", "怀念", "默契", "相处", "亲近", "陪伴",
)


def collect_material(data: Path, persona_id, days, config, *, single_persona, now=None):
    plugin_data = data / "plugin_data"
    materials = []
    warnings = []
    if config["enable_memory_source"]:
        try:
            materials.extend(memory_source.collect(
                plugin_data / "astrbot_plugin_memory_companion" / "memory_companion.db",
                persona_id, days, include_legacy=single_persona, now=now,
            ))
        except sqlite3.OperationalError:
            warnings.append("长期记忆库暂不可读")
    if config["enable_companion_source"]:
        root = plugin_data / "astrbot_plugin_private_companion" / "installations"
        for path in sorted(root.glob("*/runtime/companion-v2.sqlite3")):
            materials.extend(companion_source.collect(path, persona_id, days, single_persona=single_persona, now=now))
    return list({item.material_id: item for item in materials}.values()), warnings


def select_material(materials: list[Material], *, new_ids=frozenset()) -> list[Material]:
    prioritized = sorted(materials, key=lambda item: item.material_id not in new_ids)
    diaries = [item for item in prioritized if item.source == "diary"]
    reviews = sorted((item for item in materials if item.source == "review"),
                     key=lambda item: (item.material_id in new_ids, item.day), reverse=True)[:REVIEW_LIMIT]
    growth = [item for item in prioritized if item.source == "growth"]
    memory_groups = defaultdict(list)
    for item in (entry for entry in materials if entry.source == "memory"):
        preferred = item.title in PERSONAL_MEMORY_TYPES or any(word in item.text for word in PERSONAL_TOPICS)
        memory_groups[item.material_id in new_ids, preferred].append(item)

    # Spend each source's budget independently, giving personal memories first choice.
    selected = []
    used = Counter()
    limits = {"memory": 52000, "diary": 26000, "review": 10000, "growth": 4000}

    def take(item):
        excerpt = item.text[:EXCERPT_LENGTH[item.source]]
        cost = len(excerpt) + 200
        if used[item.source] + cost <= limits[item.source]:
            selected.append(replace(item, text=excerpt))
            used[item.source] += cost

    for item in diaries + reviews + growth:
        take(item)
    for key in ((True, True), (True, False), (False, True), (False, False)):
        for item in _across_days_and_types(memory_groups[key]):
            take(item)
    return selected


def _across_days_and_types(memories):
    buckets = defaultdict(deque)
    for item in memories:
        buckets[item.day, item.title].append(item)
    while buckets:
        for key in list(buckets):
            queue = buckets[key]
            yield queue.popleft()
            if not queue:
                del buckets[key]


def _new_material_ids(materials, last_scan):
    if last_scan is None:
        return None
    cutoff = datetime.fromisoformat(last_scan["material_cutoff_at"] or last_scan["scanned_at"])
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    cutoff_day = cutoff.astimezone().date().isoformat()
    new_ids = set()
    for material in materials:
        if material.recorded_at:
            try:
                recorded = datetime.fromisoformat(material.recorded_at)
            except ValueError:
                pass
            else:
                if recorded.tzinfo is None:
                    recorded = recorded.replace(tzinfo=timezone.utc)
                if recorded > cutoff:
                    new_ids.add(material.material_id)
                continue
        if material.day > cutoff_day:
            new_ids.add(material.material_id)
    return new_ids


async def run_scan(generate, persona_id, prompt, materials, settings, *,
                   store=None, dry=False, on_phase=None, material_cutoff_at=None):
    material_cutoff_at = material_cutoff_at or now_utc()
    last_scan = store.last_scan(persona_id) if store is not None else None
    new_ids = _new_material_ids(materials, last_scan)
    min_observations = max(1, int(settings["min_observations"]))
    counts = dict(Counter(item.source for item in materials))
    selected = select_material(materials, new_ids=new_ids or frozenset())
    fingerprint = scan_hash(
        persona_id, prompt, sorted(selected, key=lambda item: item.material_id),
        settings | {"proposal_policy": 3},
    )
    result = {
        "counts": counts, "used": dict(Counter(item.source for item in selected)),
        "candidates": [], "proposals": [], "ids": [], "unchanged": False, "filtered": 0, "repeated": 0,
        "new_materials": None if new_ids is None else len(new_ids),
    }
    if store is not None and not dry and store.scanned(persona_id, fingerprint):
        result["unchanged"] = True
        return result
    if new_ids is not None and not new_ids:
        if store is not None and not dry:
            store.save_scan(persona_id, fingerprint, counts, text_hash(prompt), [], [],
                            material_cutoff_at=material_cutoff_at)
        return result
    if on_phase:
        on_phase("reflect")
    history = store.proposals(persona_id) if store is not None else []
    prior_reviews = history_context(history)
    traits = await reflect(generate, selected, min_observations, history=prior_reviews, persona=prompt, new_ids=new_ids)
    min_confidence = max(0, min(100, int(settings.get("min_confidence", 0))))
    if min_confidence:
        count = len(traits)
        traits = [item for item in traits if item["confidence"] is not None and item["confidence"] >= min_confidence]
        result["filtered"] = count - len(traits)
    by_id = {item.material_id: item for item in selected}
    if on_phase:
        on_phase("propose")
    drafts = await propose(generate, prompt, traits, set(by_id), history=prior_reviews, new_ids=new_ids)
    proposals = [draft for draft in drafts if not is_repeat(draft, history, by_id, prompt)]
    result["repeated"] = len(drafts) - len(proposals)
    for entry in traits + proposals:
        entry["sources"] = [
            {"material_id": mid, "source": by_id[mid].source, "day": by_id[mid].day,
             "title": by_id[mid].title, "excerpt": by_id[mid].text[:120]}
            for mid in entry["material_ids"]
        ]
    if store is not None and not dry:
        result["ids"] = store.save_scan(persona_id, fingerprint, counts, text_hash(prompt), traits, proposals,
                                        material_cutoff_at=material_cutoff_at)
    result["candidates"] = traits
    result["proposals"] = proposals
    return result

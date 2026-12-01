"""Apply reviewed edits and restores through AstrBot's PersonaManager."""
from .evolution.proposer import apply_edit
from .models import text_hash


async def read_prompt(manager, persona_id: str) -> str:
    persona = await manager.get_persona(persona_id)
    if isinstance(persona, dict):
        return persona.get("system_prompt", persona.get("prompt")) or ""
    return persona.system_prompt or ""


async def _write(manager, persona_id, before, after):
    if text_hash(await read_prompt(manager, persona_id)) != text_hash(before):
        raise ValueError("保存前人格已变化。请查看当前人格后重新操作。")
    await manager.update_persona(persona_id=persona_id, system_prompt=after)
    if await read_prompt(manager, persona_id) != after:
        raise ValueError("未能确认人格写回。写回前的快照已保存。")


async def approve(manager, store, persona_id, proposal_id) -> int:
    proposal = store.proposal(persona_id, proposal_id)
    current = await read_prompt(manager, persona_id)
    existing = store.proposal_snapshot(persona_id, proposal_id)
    if proposal["state"] == "approved" and existing is not None:
        return existing["id"]
    if proposal["state"] != "pending":
        raise ValueError("这条提案已审阅")
    if existing is not None and text_hash(current) == existing["after_hash"]:
        store.finish_write(existing["id"], after=current)
        return existing["id"]
    if text_hash(current) != proposal["base_persona_hash"]:
        raise ValueError("人格已变化，请重新扫描生成基于当前人格的提案。")
    new_prompt = apply_edit(current, proposal)
    snapshot_id = store.backup(persona_id, current, text_hash(new_prompt), proposal_id=proposal_id)
    await _write(manager, persona_id, current, new_prompt)
    store.finish_write(snapshot_id, after=new_prompt)
    return snapshot_id


async def approve_batch(manager, store, persona_id, proposal_ids) -> int:
    ids = sorted(set(proposal_ids))
    if not 2 <= len(ids) <= 20:
        raise ValueError("请选择 2 到 20 条不同的待审提案。")
    proposals = [store.proposal(persona_id, proposal_id) for proposal_id in ids]
    existing = store.batch_snapshot(persona_id, ids)
    if existing is not None and existing["applied_at"] and all(item["state"] == "approved" for item in proposals):
        return existing["id"]
    if any(item["state"] != "pending" for item in proposals):
        raise ValueError("所选提案已有审阅状态，请刷新后重新勾选。")
    before = await read_prompt(manager, persona_id)
    base_hash = text_hash(before)
    if existing is not None and not existing["applied_at"] and base_hash == existing["after_hash"]:
        store.finish_write(existing["id"], after=before)
        return existing["id"]
    stale = [item["id"] for item in proposals if item["base_persona_hash"] != base_hash]
    if stale:
        numbers = "、".join(f"#{item}" for item in stale)
        raise ValueError(f"提案 {numbers} 的人设版本已变化。请重新扫描或调整所选提案。")

    after = before
    spans = []
    section_titles = set()
    for proposal in proposals:
        excerpt = proposal["before_excerpt"].strip()
        original_match = bool(excerpt and before.count(excerpt) == 1)
        if original_match != bool(excerpt and after.count(excerpt) == 1):
            raise ValueError("所选提案的改动互相影响，请逐条审阅。")
        if original_match:
            start = before.index(excerpt)
            end = start + len(excerpt)
            if any(start < right and left < end for left, right in spans):
                raise ValueError("所选提案修改了同一段人设，请逐条审阅。")
            spans.append((start, end))
        else:
            title = " ".join(proposal["title"].split())
            if title in section_titles:
                raise ValueError("所选提案修改了同一个设定标题，请逐条审阅。")
            section_titles.add(title)
        updated = apply_edit(after, proposal)
        if updated == after:
            raise ValueError(f"提案 #{proposal['id']} 没有可写入的变化，请逐条审阅。")
        after = updated
    snapshot_id = store.backup(persona_id, before, text_hash(after), proposal_ids=ids)
    await _write(manager, persona_id, before, after)
    store.finish_write(snapshot_id, after=after)
    return snapshot_id


async def rollback(manager, store, persona_id, snapshot_id=None) -> int:
    target = store.snapshot(persona_id, snapshot_id)
    if target is None:
        raise ValueError("找不到可回滚的快照")
    current = await read_prompt(manager, persona_id)
    before = target["before_prompt"]
    if current == before:
        return target["id"]
    backup_id = store.backup(persona_id, current, text_hash(before), rollback_of=target["id"])
    await _write(manager, persona_id, current, before)
    store.finish_write(backup_id)
    return backup_id

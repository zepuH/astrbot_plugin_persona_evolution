import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from astrbot_plugin_persona_evolution.applier import approve, approve_batch, rollback
from astrbot_plugin_persona_evolution.collectors import companion_source
from astrbot_plugin_persona_evolution.evolution.novelty import is_repeat
from astrbot_plugin_persona_evolution.evolution.proposer import apply_edit
from astrbot_plugin_persona_evolution.models import Material, json_text, text_hash
from astrbot_plugin_persona_evolution.scan import run_scan, select_material
from astrbot_plugin_persona_evolution.store import Store


PERSONA = "角色喜欢和熟悉的人聊天。\n她擅长陪对方闲聊。"
MATERIALS = [
    Material("memory:1", "memory", "2026-11-30", "资料主体是用户", "闲聊", "用户喜欢咖啡。角色帮她留了一段安静时间。"),
    Material("diary:2", "diary", "2026-11-30", "角色的日记", "复盘", "我渐渐喜欢慢慢陪人待着，往后也想把安静留给对方。"),
]
SETTINGS = {"min_observations": 2}


class FakeManager:
    def __init__(self, prompt=PERSONA):
        self.prompt = prompt
        self.before_update = None

    async def get_persona(self, persona_id):
        return SimpleNamespace(system_prompt=self.prompt)

    async def update_persona(self, *, persona_id, system_prompt):
        if self.before_update:
            self.before_update()
        self.prompt = system_prompt


class TestEvolution(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "evolution.sqlite3")
        self.calls = []

    async def generate(self, system, prompt):
        self.calls.append((system, prompt))
        if "trait_index" in system:
            return json_text([{
                "trait_index": 1, "operation": "revise", "title": "安静地在场",
                "before_excerpt": "已有句子的近似写法", "after_text": "也愿意安静地陪人待着，给对方留出开口的时间。",
                "reason": "在相处里逐渐明确的陪伴方式", "material_ids": ["diary:2"],
            }])
        self.assertIn("谁说、谁做、谁喜欢", system)
        self.assertIn("一条日记", system)
        self.assertIn("资料主体是用户", prompt)
        return json_text([{
            "dimension": "关系定位", "title": "安静地在场",
            "trait": "愿意做可以安静共处的陪伴者。",
            "reason": "日记明确提出长期意愿，互动中也实践过。",
            "material_ids": ["diary:2"],
        }])

    async def scan(self, *, dry=False):
        return await run_scan(self.generate, "default", PERSONA, MATERIALS, SETTINGS, store=self.store, dry=dry)

    async def test_subject_single_diary_and_fallback_proposal(self):
        result = await self.scan()
        self.assertEqual(len(result["ids"]), 1)
        self.assertEqual(result["candidates"][0]["material_ids"], ["diary:2"])
        self.assertNotIn("咖啡", result["proposals"][0]["after_text"])
        self.assertIn("+## 人格演化", result["proposals"][0]["diff"])
        payload = json.loads(self.calls[0][1])
        self.assertFalse(payload["has_scan_history"])
        self.assertTrue(all(item["is_new"] for item in payload["materials"]))

    async def test_scan_reports_both_model_phases_before_generating(self):
        progress = []

        async def generate(system, prompt):
            expected_phase = "propose" if "trait_index" in system else "reflect"
            self.assertEqual(progress[-1], expected_phase)
            return await self.generate(system, prompt)

        await run_scan(generate, "default", PERSONA, MATERIALS, SETTINGS, dry=True, on_phase=progress.append)
        self.assertEqual(progress, ["reflect", "propose"])

    async def test_scan_uses_review_history_and_skips_a_renamed_repeat(self):
        first = await run_scan(
            self.generate, "default", PERSONA, MATERIALS, SETTINGS, store=self.store,
            material_cutoff_at="2026-11-30T09:00:00+00:00",
        )
        proposal_id = first["ids"][0]
        self.store.reject("default", proposal_id, "已经审阅")
        new = Material("diary:new", "diary", "2026-11-30", "角色", "日记", "新记录",
                       recorded_at="2026-11-30T09:00:01+00:00")

        async def generate(system, prompt):
            self.assertIn('"state":"rejected"', prompt)
            self.assertIn('"decision_note":"已经审阅"', prompt)
            if "trait_index" in system:
                result = await self.generate(system, prompt)
                return result.replace('"title":"安静地在场"', '"title":"把安静留给彼此"').replace('"diary:2"', '"diary:new"')
            payload = json.loads(prompt)
            self.assertEqual(payload["persona"], PERSONA)
            self.assertTrue(payload["has_scan_history"])
            flags = {item["material_id"]: item["is_new"] for item in payload["materials"]}
            self.assertEqual(flags, {"diary:new": True, "diary:2": False, "memory:1": False})
            self.assertEqual(payload["review_history"][0]["after_text"], first["proposals"][0]["after_text"])
            return (await self.generate(system, prompt)).replace('"diary:2"', '"diary:new"')

        preview = await run_scan(
            generate, "default", PERSONA, MATERIALS + [new], SETTINGS, store=self.store, dry=True,
        )
        self.assertEqual(preview["new_materials"], 1)
        self.assertEqual(preview["repeated"], 1)
        self.assertEqual(preview["proposals"], [])
        self.assertEqual(len(self.store.proposals("default")), 1)

    async def test_incremental_scan_ignores_drafts_with_only_old_evidence(self):
        self.store.save_scan("default", "prior-scan", {}, text_hash(PERSONA), [], [],
                             material_cutoff_at="2026-11-30T09:00:00+00:00")
        new = Material("diary:new", "diary", "2026-11-30", "角色", "日记", "新记录",
                       recorded_at="2026-11-30T09:00:01+00:00")
        materials = MATERIALS + [new]
        preview = await run_scan(self.generate, "default", PERSONA, materials, SETTINGS, store=self.store, dry=True)
        self.assertEqual(preview["candidates"], [])
        self.assertEqual(len(self.calls), 1)

        async def generate(system, prompt):
            result = await self.generate(system, prompt)
            return result if "trait_index" in system else result.replace('"diary:2"', '"diary:new"')

        preview = await run_scan(generate, "default", PERSONA, materials, SETTINGS, store=self.store, dry=True)
        self.assertEqual(len(preview["candidates"]), 1)
        self.assertEqual(preview["proposals"], [])

    async def test_only_completed_scans_advance_cutoff(self):
        self.store.save_scan("default", "prior-scan", {}, text_hash(PERSONA), [], [],
                             material_cutoff_at="2026-11-30T09:00:00+00:00")
        new = Material("diary:new", "diary", "2026-11-30", "角色", "日记", "新记录",
                       recorded_at="2026-11-30T09:00:01+00:00")
        materials = MATERIALS + [new]
        cutoff = "2026-11-30T10:00:00+00:00"

        async def fail(system, prompt):
            raise TimeoutError()

        async def empty(system, prompt):
            self.calls.append(prompt)
            return "[]"

        async def scan(generate, *, dry=False, settings=SETTINGS):
            return await run_scan(generate, "default", PERSONA, materials, settings, store=self.store, dry=dry,
                                  material_cutoff_at=cutoff)

        with self.assertRaises(TimeoutError):
            await scan(fail)
        self.assertEqual((await scan(empty, dry=True))["new_materials"], 1)
        self.assertEqual(self.store.last_scan("default")["input_hash"], "prior-scan")
        result = await scan(empty)
        self.assertEqual(result["new_materials"], 1)
        self.assertEqual(result["proposals"], [])
        self.assertEqual(self.store.last_scan("default")["material_cutoff_at"], cutoff)
        self.assertEqual((await scan(fail, settings=SETTINGS | {"min_confidence": 70}))["new_materials"], 0)

    def test_same_passage_can_be_reviewed_with_new_evidence(self):
        previous_text = "角色喜欢在熟人疲惫时安静地陪着对方。"
        history = [{"title": "安静陪伴", "after_text": previous_text, "created_at": "2026-11-18",
                    "material_ids": ["diary:old", "memory:old"]}]
        draft = {"title": "逐渐喜欢共处", "before_excerpt": previous_text,
                 "after_text": "熟人疲惫时会先问对方更想独处还是一起待着。",
                 "material_ids": ["diary:old", "memory:old", "diary:other"]}
        older = Material("diary:other", "diary", "2026-11-17", "角色", "", "旧记录")
        newer = Material("diary:other", "diary", "2026-11-20", "角色", "", "新记录")
        self.assertTrue(is_repeat(draft, history, {older.material_id: older}, previous_text))
        self.assertFalse(is_repeat(draft, history, {newer.material_id: newer}, previous_text))
        draft["before_excerpt"] = "角色喜欢和熟悉的人聊天。"
        self.assertFalse(is_repeat(draft, history, {older.material_id: older}, previous_text))

    async def test_confidence_threshold_can_end_scan_without_proposal(self):
        async def generate(system, prompt):
            raw = await self.generate(system, prompt)
            if "trait_index" in system:
                return raw
            return raw.replace('"dimension"', '"confidence":65,"dimension"', 1)

        settings = SETTINGS | {"min_confidence": 70}
        result = await run_scan(generate, "default", PERSONA, MATERIALS, settings, store=self.store)
        self.assertEqual(result["filtered"], 1)
        self.assertEqual(result["proposals"], [])
        self.assertEqual(len(self.calls), 1)
        allowed = await run_scan(generate, "default", PERSONA, MATERIALS, settings | {"min_confidence": 65}, dry=True)
        self.assertEqual(allowed["proposals"][0]["confidence"], 65)

    def add_batch_proposals(self, second_excerpt="她擅长陪对方闲聊。"):
        traits = [{"dimension": "关系定位", "title": "相处偏好"},
                  {"dimension": "性格底色微调", "title": "谈话节奏"}]
        edits = [
            {"trait_index": 1, "title": "相处偏好", "before_excerpt": "角色喜欢和熟悉的人聊天。",
             "after_text": "角色喜欢与熟悉的人交流日常。"},
            {"trait_index": 2, "title": "谈话节奏", "before_excerpt": second_excerpt,
             "after_text": "聊天时愿意给对方留出思考和开口的时间。"},
        ]
        return self.store.save_scan("default", "batch", {}, text_hash(PERSONA), traits, edits)

    async def test_batch_is_one_write_one_snapshot_and_can_restore(self):
        ids = self.add_batch_proposals()
        manager = FakeManager()
        writes = []

        def before_update():
            snapshot = self.store.batch_snapshot("default", ids)
            self.assertEqual(snapshot["before_prompt"], PERSONA)
            self.assertIsNone(snapshot["applied_at"])
            writes.append(snapshot["id"])

        manager.before_update = before_update
        snapshot_id = await approve_batch(manager, self.store, "default", list(reversed(ids)))
        self.assertEqual(writes, [snapshot_id])
        self.assertEqual(await approve_batch(manager, self.store, "default", ids), snapshot_id)
        detail = self.store.snapshot_detail("default", snapshot_id)
        self.assertEqual(detail["proposal_ids"], ids)
        self.assertEqual(detail["before_prompt"], PERSONA)
        self.assertEqual(detail["after_prompt"], manager.prompt)
        self.assertTrue(all(self.store.proposal("default", item)["state"] == "approved" for item in ids))
        manager.before_update = None
        await rollback(manager, self.store, "default", snapshot_id)
        self.assertEqual(manager.prompt, PERSONA)
        self.assertTrue(all(self.store.proposal("default", item)["state"] == "rolled_back" for item in ids))

    async def test_batch_conflicts_or_manual_edits_leave_everything_pending(self):
        ids = self.add_batch_proposals(second_excerpt="喜欢和熟悉的人聊天")
        for prompt, error in [(PERSONA + "\n手动修改", "版本已变化"), (PERSONA, "互相影响|同一段")]:
            manager = FakeManager(prompt)
            with self.assertRaisesRegex(ValueError, error):
                await approve_batch(manager, self.store, "default", ids)
            self.assertEqual(manager.prompt, prompt)
            self.assertIsNone(self.store.batch_snapshot("default", ids))
            self.assertTrue(all(self.store.proposal("default", item)["state"] == "pending" for item in ids))

    async def test_identical_scan_skips_models_and_dry_run_does_not_write(self):
        preview = await self.scan(dry=True)
        self.assertTrue(preview["proposals"])
        self.assertIsNone(self.store.last_scan("default"))
        self.assertEqual(self.store.proposals("default"), [])
        saved = await self.scan()
        again = await self.scan()
        self.assertEqual(len(saved["ids"]), 1)
        self.assertTrue(again["unchanged"])
        self.assertEqual(len(self.calls), 4)

    async def test_approval_snapshot_is_committed_before_write_and_rollback_restores(self):
        proposal_id = (await self.scan())["ids"][0]
        manager = FakeManager()
        manager.before_update = lambda: self.assertEqual(
            self.store.proposal_snapshot("default", proposal_id)["before_prompt"], PERSONA
        )
        snapshot_id = await approve(manager, self.store, "default", proposal_id)
        self.assertIn("## 人格演化", manager.prompt)
        self.assertEqual(self.store.proposal("default", proposal_id)["state"], "approved")
        self.assertEqual(await approve(manager, self.store, "default", proposal_id), snapshot_id)
        detail = self.store.snapshot_detail("default", snapshot_id)
        self.assertEqual(detail["before_prompt"], PERSONA)
        self.assertEqual(detail["after_prompt"], manager.prompt)
        self.assertIn("+## 人格演化", detail["diff"])
        self.assertIn("安静", detail["proposal_title"])
        with self.assertRaisesRegex(ValueError, "找不到"):
            self.store.snapshot_detail("another-persona", snapshot_id)
        manager.before_update = None
        evolved = manager.prompt
        backup_id = await rollback(manager, self.store, "default", snapshot_id)
        self.assertEqual(manager.prompt, PERSONA)
        self.assertEqual(self.store.snapshot("default", backup_id)["before_prompt"], evolved)
        self.assertEqual(self.store.proposal("default", proposal_id)["state"], "rolled_back")
        detail = self.store.snapshot_detail("default", backup_id)
        self.assertEqual(detail["before_prompt"], evolved)
        self.assertEqual(detail["after_prompt"], PERSONA)
        self.assertIn("-## 人格演化", detail["diff"])

    def test_snapshot_with_unverifiable_after_prompt_keeps_original(self):
        snapshot_id = self.store.backup("default", PERSONA, "unavailable")
        self.store.finish_write(snapshot_id, after=None)
        detail = self.store.snapshot_detail("default", snapshot_id)
        self.assertEqual(detail["before_prompt"], PERSONA)
        self.assertIsNone(detail["after_prompt"])
        self.assertIsNone(detail["diff"])

    async def test_user_edit_blocks_approval_before_snapshot(self):
        proposal_id = (await self.scan())["ids"][0]
        manager = FakeManager(PERSONA + "\n手动补充")
        with self.assertRaisesRegex(ValueError, "人格已变化"):
            await approve(manager, self.store, "default", proposal_id)
        self.assertIsNone(self.store.proposal_snapshot("default", proposal_id))
        self.assertTrue(manager.prompt.endswith("手动补充"))

    async def test_rejected_proposal_cannot_be_applied(self):
        proposal_id = (await self.scan())["ids"][0]
        self.store.reject("default", proposal_id, "保留原设定")
        with self.assertRaisesRegex(ValueError, "已审阅"):
            await approve(FakeManager(), self.store, "default", proposal_id)
        self.assertEqual(self.store.proposal("default", proposal_id)["decision_note"], "保留原设定")

    def test_missing_companion_tables_or_database(self):
        path = self.root / "companion-v2.sqlite3"
        self.assertEqual(companion_source.collect(path, "default", 30), [])
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE role_journals(incompatible TEXT)")
        self.assertEqual(companion_source.collect(path, "default", 30), [])

    def test_selection_caps_recent_reviews_and_prioritizes_personal_memory(self):
        reviews = [
            Material(f"review:{day}", "review", f"2026-11-{day:02}", "角色", "复盘", "复盘内容")
            for day in range(1, 10)
        ]
        routine = [
            Material(f"memory:{index}", "memory", "2026-11-29", "会话", "assertion", "日程安排" * 160)
            for index in range(140)
        ]
        personal = Material("memory:older", "memory", "2026-11-05", "角色", "conversation_summary",
                            "她喜欢用小说里的城市给自己的画取名字。")
        selected = select_material(routine + reviews + MATERIALS + [personal])
        self.assertEqual([item.day for item in selected if item.source == "review"],
                         [f"2026-11-{day:02}" for day in range(9, 3, -1)])
        self.assertEqual(selected[0].source, "diary")
        self.assertIn(personal, selected)
        self.assertNotIn(routine[-1].material_id, {item.material_id for item in selected})

    def test_local_replace_and_existing_evolution_entry_update(self):
        proposal = {"title": "安静地在场", "before_excerpt": "她擅长陪对方闲聊。", "after_text": "喜欢安静相伴。"}
        self.assertEqual(apply_edit(PERSONA, proposal), "角色喜欢和熟悉的人聊天。\n喜欢安静相伴。")
        parent = "原文\n\n## 人格演化\n\n- **安静地在场** 旧内容\n\n## 别的设定\n保留"
        proposal["before_excerpt"] = "近似而不同的旧内容"
        self.assertEqual(
            apply_edit(parent, proposal),
            "原文\n\n## 人格演化\n\n- **安静地在场** 喜欢安静相伴。\n\n## 别的设定\n保留",
        )


if __name__ == "__main__":
    unittest.main()

"""AstrBot entry point for Persona Evolution."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.star.filter.command import GreedyStr
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .applier import approve, read_prompt, rollback
from .model_fallback import ScanModel, failure_kind
from .page_api import PageApi
from .models import now_utc
from .scan import collect_material, run_scan
from .store import Store


PLUGIN = "astrbot_plugin_persona_evolution"
DEFAULTS = {
    "target_persona_id": "default",
    "llm_provider_id": "",
    "fallback_llm_provider_id": "",
    "scan_interval_days": 7,
    "min_observations": 2,
    "min_confidence": 70,
    "enable_memory_source": True,
    "enable_companion_source": True,
    "admin_only": True,
}
HELP = "/pevolve status | scan [days] [dry] | candidates | list | show <id> | approve <id> | reject <id> [reason] | rollback [snapshot_id]"
LABEL = {"memory": "记忆", "diary": "日记", "review": "复盘", "growth": "成长"}
STATE = {"pending": "待审", "approved": "已采纳", "rejected": "已拒绝", "rolled_back": "已回滚"}
OPERATIONS = {"add": "新增", "reinforce": "强化", "revise": "修订", "fade": "淡化"}


def counts_line(counts):
    return "、".join(f"{counts.get(key, 0)} 条{title}" for key, title in LABEL.items())


def show_proposal(item):
    lines = [f"#{item['id']} {item['title']} · {OPERATIONS[item['operation']]}", item["reason"], item["diff"]]
    lines.extend(
        f"{LABEL.get(source['source'], source['source'])} {source['day']} [{source['material_id']}] {source['excerpt']}"
        for source in item["sources"]
    )
    if item.get("decision_note"):
        lines.append(f"审阅备注 {item['decision_note']}")
    return "\n".join(lines)


class PersonaEvolution(Star):
    def __init__(self, context: Context, config):
        super().__init__(context)
        self.saved_config = config
        self.config = {**DEFAULTS, **config}
        self.persona_id = self.config["target_persona_id"].strip()
        self.data = Path(get_astrbot_data_path())
        self.store = Store(StarTools.get_data_dir(PLUGIN) / "evolution.sqlite3")
        self.lock = asyncio.Lock()
        self.scheduler = None
        self.last_attempt = None
        self.last_error = ""
        self.scan_status = None
        self.page = PageApi(self)

    async def initialize(self):
        self.page.register(PLUGIN)
        await self.restart_schedule()

    async def restart_schedule(self):
        if self.scheduler:
            self.scheduler.cancel()
            await asyncio.gather(self.scheduler, return_exceptions=True)
        self.scheduler = None
        self.last_attempt = None
        self.last_error = ""
        if self.config["scan_interval_days"] > 0 and self.config["llm_provider_id"].strip():
            self.scheduler = asyncio.create_task(self._schedule())

    async def terminate(self):
        self.page.enabled = False
        tasks = [task for task in (self.scheduler, self.page.scan_task) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _schedule(self):
        interval = timedelta(days=self.config["scan_interval_days"])
        while True:
            last = self.store.last_scan(self.persona_id)
            previous = datetime.fromisoformat(last["scanned_at"]) if last else None
            previous = self.last_attempt or previous
            now = datetime.now(timezone.utc)
            if previous is None or now - previous >= interval:
                self.last_attempt = now
                try:
                    async with self.lock:
                        await self._scan(30, False, origin="automatic")
                    self.last_error = ""
                except Exception as error:
                    self.last_error = f"自动扫描失败（{type(error).__name__}）"
                    logger.warning("[PersonaEvolution] %s", self.last_error)
            await asyncio.sleep(3600)

    async def _scan(self, days, dry, event=None, *, origin="manual"):
        status = {"state": "running", "origin": origin, "started_at": now_utc(),
                  "phase": "collect", "dry": dry}
        self.scan_status = status
        try:
            result = await self._scan_materials(days, dry, event)
        except asyncio.CancelledError:
            status.update(state="failed", message="扫描已停止。")
            raise
        except Exception as error:
            if failure_kind(error) == "timeout":
                name = "备用模型" if status.get("provider_mode") == "fallback" else "扫描模型"
                message = f"{name}响应超时，可以重新扫描。"
            elif isinstance(error, ValueError):
                message = str(error)
            else:
                message = f"扫描失败（{type(error).__name__}），详情见插件日志。"
            status.update(state="failed", message=message)
            raise
        status.update(
            state="complete", counts=result["counts"], ids=result["ids"],
            unchanged=result["unchanged"], warnings=result["warnings"],
            filtered=result["filtered"],
            repeated=result["repeated"],
            new_materials=result["new_materials"],
            preview=result["proposals"] if dry else [],
        )
        return result

    def _scan_phase(self, phase):
        self.scan_status["phase"] = phase

    def _scan_model(self, provider, mode, reason):
        self.scan_status.update({"provider_id": provider, "provider_mode": mode, "fallback_reason": reason})
        if mode == "fallback":
            self.scan_status["fallback_used"] = provider

    async def _scan_materials(self, days, dry, event):
        manager = self.context.persona_manager
        persona = await read_prompt(manager, self.persona_id)
        personas = await manager.get_all_personas()
        provider_id = self.config["llm_provider_id"].strip()
        if not provider_id and event is not None:
            provider_id = await self.context.get_current_chat_provider_id(event.unified_msg_origin)
        if not provider_id:
            raise ValueError("请在插件配置中指定人格演化模型。")
        only_default = len(personas) == 1 and self.persona_id == "default"
        material_cutoff_at = now_utc()
        materials, warnings = await asyncio.to_thread(
            collect_material, self.data, self.persona_id, days, self.config, single_persona=only_default,
        )

        async def request(provider, system, prompt, controlled_retry):
            options = {"request_max_retries": 1} if controlled_retry else {}
            reply = await self.context.llm_generate(
                chat_provider_id=provider, system_prompt=system, prompt=prompt, **options,
            )
            return reply.completion_text

        backup = self.config["fallback_llm_provider_id"].strip()
        generate = ScanModel(request, provider_id, backup, self._scan_model)
        result = await run_scan(generate, self.persona_id, persona, materials, {
            "min_observations": self.config["min_observations"],
            "min_confidence": self.config["min_confidence"], "provider": provider_id,
            **({"fallback_provider": generate.backup} if generate.backup else {}),
        }, store=self.store, dry=dry, on_phase=self._scan_phase, material_cutoff_at=material_cutoff_at)
        result["warnings"] = warnings
        if self.scan_status.get("fallback_used"):
            result["warnings"].append(f"本轮使用了备用模型 {self.scan_status['fallback_used']}。")
        return result

    async def _command(self, event, action, args):
        if action == "status" and not args:
            last = self.store.last_scan(self.persona_id)
            date = last["scanned_at"][:10] if last else "尚未扫描"
            schedule = f"每 {self.config['scan_interval_days']} 天" if self.scheduler else "未开启"
            snapshot = self.store.snapshot(self.persona_id)
            backup = f"#{snapshot['id']}" if snapshot else "暂无"
            return f"目标人格 {self.persona_id}\n自动扫描 {schedule}\n最近扫描 {date}\n最近可回滚快照 {backup}\n{self.last_error}".rstrip()
        if action == "scan":
            dry = bool(args and args[-1] == "dry")
            if dry:
                args.pop()
            if len(args) > 1 or (args and (not args[0].isdecimal() or not 1 <= int(args[0]) <= 365)):
                return "用法 /pevolve scan [1–365 天] [dry]"
            result = await self._scan(int(args[0]) if args else 30, dry, event)
            lines = [("试跑" if dry else "扫描") + " · " + counts_line(result["counts"]), *result["warnings"]]
            if result["unchanged"]:
                return "\n".join(lines + ["这批资料和人设已经扫描过。"])
            if result["new_materials"] == 0:
                return "\n".join(lines + ["上次扫描后没有新增资料。"])
            lines.append(f"提炼 {len(result['candidates'])} 条候选 · {len(result['proposals'])} 条提案")
            if result["filtered"]:
                lines.append(f"{result['filtered']} 条候选未达到置信度要求。")
            if result["repeated"]:
                lines.append(f"跳过 {result['repeated']} 条重复提案。")
            if dry:
                lines.extend(show_proposal({"id": index, **item}) for index, item in enumerate(result["proposals"], 1))
            else:
                ids = "、".join(f"#{mid}" for mid in result["ids"])
                lines.append(f"新增 {len(result['ids'])} 条待审提案" + (f" · {ids}" if ids else ""))
                if ids:
                    lines.append("用 /pevolve show <id> 查看差异与依据。")
            return "\n\n".join(lines)
        if action == "candidates" and not args:
            return "\n".join(
                f"#{row['id']} · {row['dimension']} · {row['title']}\n{row['trait']}"
                for row in self.store.candidates(self.persona_id)
            ) or "还没有候选特质。"
        if action == "list" and not args:
            return "\n".join(f"#{row['id']} {row['title']} · {STATE[row['state']]}"
                             for row in self.store.proposals(self.persona_id)) or "还没有人格提案。"
        if action == "rollback" and (not args or (len(args) == 1 and args[0].isdecimal())):
            sid = await rollback(self.context.persona_manager, self.store, self.persona_id, int(args[0]) if args else None)
            return f"已恢复人格。回滚操作快照 #{sid}。"
        if action in {"show", "approve", "reject"} and args and args[0].isdecimal():
            proposal_id = int(args[0])
            if action == "reject":
                self.store.reject(self.persona_id, proposal_id, " ".join(args[1:]))
                return f"已拒绝提案 #{proposal_id}。"
            if len(args) == 1 and action == "show":
                return show_proposal(self.store.proposal(self.persona_id, proposal_id))
            if len(args) == 1:
                sid = await approve(self.context.persona_manager, self.store, self.persona_id, proposal_id)
                return f"已采纳提案 #{proposal_id}，写回前快照 #{sid}。"
        return HELP

    @filter.command("pevolve")
    async def pevolve(self, event, arguments: GreedyStr):
        parts = str(arguments).split()
        action = parts[0] if parts else "status"
        if not event.is_admin() and (self.config["admin_only"] or action != "status"):
            yield event.plain_result("此操作需要 AstrBot 管理员权限。")
            return
        # These commands can show private memory excerpts and persona text.
        if action != "status" and not event.is_private_chat():
            yield event.plain_result("请在与机器人的私聊中管理人格提案。")
            return
        try:
            async with self.lock:
                reply = await self._command(event, action, parts[1:])
        except ValueError as error:
            reply = str(error)
        except Exception as error:
            logger.warning("[PersonaEvolution] %s failed: %s", action, type(error).__name__)
            reply = f"操作失败（{type(error).__name__}），请查看 AstrBot 日志。"
        yield event.plain_result(reply)

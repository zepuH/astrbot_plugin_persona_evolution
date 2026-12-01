"""Routes for the authenticated AstrBot plugin page."""
import asyncio

from astrbot.api import logger
from astrbot.api.web import request

from .applier import approve, approve_batch, rollback


CONFIG_FIELDS = (
    "target_persona_id", "llm_provider_id", "fallback_llm_provider_id", "scan_interval_days", "min_confidence",
)
PROPOSAL_FIELDS = (
    "id", "title", "operation", "state", "reason", "diff", "sources", "decision_note", "created_at", "confidence",
)


def _ok(data):
    return {"status": "ok", "data": data}


def _error(message):
    return {"status": "error", "message": message}


class PageApi:
    def __init__(self, plugin):
        self.plugin = plugin
        self.enabled = False
        self.scan_task = None

    def register(self, plugin_name):
        register = self.plugin.context.register_web_api
        register(f"/{plugin_name}/page/state", self.state, ["GET"], "人格演化")
        register(f"/{plugin_name}/page/snapshot", self.snapshot, ["GET"], "查看人格快照")
        register(f"/{plugin_name}/page/action", self.action, ["POST"], "管理人格演化")
        self.enabled = True

    async def _options(self):
        context = self.plugin.context
        personas = [persona.persona_id for persona in await context.persona_manager.get_all_personas()]
        providers = sorted({provider.meta().id for provider in context.get_all_providers()})
        return personas, providers

    async def state(self):
        if not request.username or not self.enabled:
            return _error("请从 AstrBot 后台打开已启用的人格演化插件。")
        personas, providers = await self._options()
        plugin = self.plugin
        persona_id = plugin.persona_id
        last = plugin.store.last_scan(persona_id)
        proposals = [{key: item.get(key) for key in PROPOSAL_FIELDS}
                     for item in plugin.store.proposals(persona_id)]
        return _ok({
            "config": {key: plugin.config[key] for key in CONFIG_FIELDS},
            "personas": personas,
            "providers": providers,
            "last_scan": last["scanned_at"] if last else None,
            "schedule_active": plugin.scheduler is not None,
            "schedule_error": plugin.last_error,
            "busy": self._busy(),
            "scan": self._scan_status(),
            "proposals": proposals,
            "snapshots": plugin.store.snapshots(persona_id),
        })

    def _busy(self) -> bool:
        return self.plugin.lock.locked() or (self.scan_task is not None and not self.scan_task.done())

    async def snapshot(self):
        if not request.username or not self.enabled:
            return _error("请从 AstrBot 后台打开已启用的人格演化插件。")
        persona_id = request.query.get("persona_id")
        if persona_id != self.plugin.persona_id:
            return _error("目标人格已切换，请刷新页面。")
        snapshot_id = request.query.get("id", type=int)
        if snapshot_id is None or not 1 <= snapshot_id < 2**63:
            return _error("请选择要查看的快照。")
        try:
            return _ok(self.plugin.store.snapshot_detail(persona_id, snapshot_id))
        except ValueError as error:
            return _error(str(error))

    def _scan_status(self):
        status = self.plugin.scan_status
        if status is None:
            return None
        return status | {
            "preview": [{key: item.get(key) for key in PROPOSAL_FIELDS} | {"id": index}
                        for index, item in enumerate(status.get("preview", ()), 1)],
        }

    async def action(self):
        if not request.username or not self.enabled:
            return _error("请从 AstrBot 后台打开已启用的人格演化插件。")
        body = await request.json(default=None)
        if not isinstance(body, dict):
            return _error("请求格式无效。")
        try:
            return _ok(await self._dispatch(body))
        except ValueError as error:
            return _error(str(error))
        except Exception as error:
            logger.warning("[PersonaEvolution] Page action failed: %s", type(error).__name__)
            return _error("操作失败，请查看 AstrBot 插件日志。")

    async def _dispatch(self, body):
        plugin = self.plugin
        action = body.get("action")
        if self._busy():
            raise ValueError("人格演化正在处理，请稍后再操作。")
        if action == "scan":
            days = body.get("days", 30)
            dry = body.get("dry", False)
            if type(days) is not int or not 1 <= days <= 365 or type(dry) is not bool:
                raise ValueError("扫描天数须为 1 至 365 天。")
            if not plugin.config["llm_provider_id"].strip():
                raise ValueError("请先在运行设置中选择并保存扫描模型。")
            self.scan_task = asyncio.create_task(self._run_scan(days, dry))
            return {"message": "扫描已开始。"}
        async with plugin.lock:
            if action == "settings":
                await self._save_config(body)
                return {"message": "设置已保存。"}
            target = body.get("persona_id")
            if target != plugin.persona_id:
                raise ValueError("目标人格已切换，请刷新页面。")
            if action == "approve_batch":
                ids = body.get("ids")
                if not isinstance(ids, list) or not 2 <= len(ids) <= 20 or any(
                    type(item) is not int or not 1 <= item < 2**63 for item in ids
                ) or len(set(ids)) != len(ids):
                    raise ValueError("请选择 2 到 20 条不同的待审提案。")
                sid = await approve_batch(plugin.context.persona_manager, plugin.store, target, ids)
                return {"message": f"已采纳 {len(ids)} 条提案，写回前快照 #{sid}。"}
            entry_id = body.get("id")
            if type(entry_id) is not int or not 1 <= entry_id < 2**63:
                raise ValueError("请选择要操作的提案或快照。")
            if action == "approve":
                sid = await approve(plugin.context.persona_manager, plugin.store, target, entry_id)
                return {"message": f"已采纳，写回前快照 #{sid}。"}
            if action == "reject":
                reason = body.get("reason", "")
                if not isinstance(reason, str) or len(reason) > 500:
                    raise ValueError("拒绝理由最多 500 字。")
                plugin.store.reject(target, entry_id, reason.strip())
                return {"message": "已拒绝提案。"}
            if action == "rollback":
                sid = await rollback(plugin.context.persona_manager, plugin.store, target, entry_id)
                return {"message": f"已恢复人格，回滚快照 #{sid}。"}
        raise ValueError("不支持的操作。")

    async def _save_config(self, body):
        plugin = self.plugin
        personas, providers = await self._options()
        target = body.get("target_persona_id")
        provider = body.get("llm_provider_id")
        backup = body.get("fallback_llm_provider_id", plugin.config["fallback_llm_provider_id"])
        days = body.get("scan_interval_days")
        confidence = body.get("min_confidence", plugin.config["min_confidence"])
        if target not in personas:
            raise ValueError("请选择存在的目标人格。")
        if provider not in providers and provider != "":
            raise ValueError("请选择可用的聊天模型。")
        if not isinstance(backup, str):
            raise ValueError("请选择可用的备用模型，或留空。")
        if backup and (backup not in providers or backup == provider):
            raise ValueError("请选择与主模型不同的可用备用模型。")
        if type(days) is not int or not 0 <= days <= 365:
            raise ValueError("自动扫描间隔须为 0 至 365 天。")
        if days and not provider:
            raise ValueError("开启自动扫描前请先选择模型。")
        if type(confidence) is not int or not 0 <= confidence <= 100:
            raise ValueError("最低提案置信度须为 0 至 100 的整数。")
        config = dict(zip(CONFIG_FIELDS, (target, provider, backup, days, confidence)))
        if all(plugin.config[key] == value for key, value in config.items()):
            return
        plugin.saved_config.save_config(config)
        plugin.config.update(config)
        plugin.persona_id = target
        plugin.scan_status = None
        await plugin.restart_schedule()

    async def _run_scan(self, days, dry):
        try:
            async with self.plugin.lock:
                await self.plugin._scan(days, dry)
        except Exception as error:
            logger.warning("[PersonaEvolution] Page scan failed: %s", type(error).__name__)

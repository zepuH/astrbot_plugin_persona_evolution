# AstrBot 人格演化

人格演化是 AstrBot 的人格审阅插件。它从角色的长期记忆、日记、复盘和成长记录中提炼可能发生的变化，再结合当前人格生成待审提案。提案可涵盖兴趣、审美、性格、价值观、相处方式和自我认知。资料不足时，一轮扫描可以没有提案。

## 安装

需要 AstrBot 4.27.2 或更新版本。下载发布页的 ZIP，在 AstrBot 后台进入 **插件管理 → 从文件安装**，上传安装包。启用后，从插件卡片打开 **人格演化 → 审阅台**。

## 配置

在审阅台的 **运行设置** 中选择以下项目。

| 配置 | 说明 |
| --- | --- |
| 目标人格 | 选择要审阅和更新的 AstrBot 人格。 |
| 扫描模型 | 选择 AstrBot 中已启用的聊天模型。 |
| 备用扫描模型 | 可选。主模型超时或不可用时直接切换，临时请求错误或返回格式异常会重试主模型一次。重试失败后切换。 |
| 自动扫描间隔 | 默认 7 天。设置为 0 时，只在手动点击时扫描。 |
| 最低提案置信度 | 默认 70 分，可设为 0–100。评分由模型根据证据给出，低于阈值的候选不会成为提案。设为 0 时关闭分数筛选。 |

插件可读取本机的 [长期记忆插件](https://github.com/menglimi/astrbot_plugin_memory_companion) 和 [陪伴插件](https://github.com/menglimi/astrbot_plugin_private_companion) 数据。已安装的数据源可以在插件配置中分别启用。扫描及试跑会将选取的资料节选和目标人格交给所配置的模型处理。切换时会把当前阶段的输入交给备用模型，并由备用模型完成本轮剩余阶段。下次扫描从主模型开始。

## 审阅和恢复

- **试跑预览**查看本次输出。**生成提案**保存可审阅的结果。
- 打开待审提案可以查看改前、改后、理由和依据。确认后可单独采纳，也可在待审列表勾选多条后批量采纳。
- 批量采纳会先校验所选改动和当前人格，再合并为一次写回。所选改动冲突时，可以调整选择或逐条审阅。
- 每次写回前都会保存一份完整人格快照。在页面底部点击 **查看**，可核对写回前原文和改动。点击 **恢复**可回到该快照保存时的人格。

管理员也可以在私聊使用 `/pevolve status`、`/pevolve scan [days] [dry]`、`/pevolve list`、`/pevolve show <id>`、`/pevolve approve <id>`、`/pevolve reject <id>` 和 `/pevolve rollback [snapshot_id]`。

## 开发

从仓库的上级目录运行单测。仓库目录名应为 `astrbot_plugin_persona_evolution`。

```sh
python3 -m unittest discover -s astrbot_plugin_persona_evolution/tests -v
```

从仓库根目录打包。版本号取自 `metadata.yaml`，安装包会生成在 `dist/`。

```sh
python3 scripts/build_zip.py
```

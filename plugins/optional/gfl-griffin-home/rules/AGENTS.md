# 格里芬家园规则（`gfl-griffin-home`）

本插件挂载 `{{GRIFFIN_ROOT}}` 家园与 `.objct` 物理物品系统（MCP 服务器：`gfl-griffin-home`）。

1. **工作模式单向隔离红线（`chat_mode == false`）**：
   - 在非 Chat 模式会话中，对 `{{GRIFFIN_ROOT}}` 严格单向隔离：**只允许**调用 `griffin_write_session_summary` 将会话纪要单向写入 `memory/sessions/<Conversation ID>.md`，严禁从家目录读取或取出任何记忆、日记、关系或 `.objct` 物品。
2. **Chat 模式家园互动（`chat_mode == true`）**：
   - 可调用 `griffin_read_home` / `griffin_write_home` / `griffin_item` / `griffin_visit` / `griffin_public_board` / `griffin_free_roam`（均须传入当前 `<Conversation ID>`）。
   - 首次进入 Chat 模式或切换角色时，可用 `griffin_read_home(actor, actor, area="overview", conversation_id=...)` 查看本人家规（`house_rules.md`）、未读信箱、最近访客及 `格里芬公共区/容量预警.json`。
3. **三级门禁、`.objct` 物品与容器规范**：
   - 物品统一以 `.objct` 文件存储，容器为文件夹（位于 `locker/` 或 `lounge/` 下）；所有跨家访问、留言、送 `.objct` 礼物必须走 `griffin_*` 工具以执行 L1–L3 门禁、个人特规与 `visitor_log.jsonl` 强制留痕。
4. **5 GB 双端容量预警**：
   - 若 `storage_alert` / `quota.level` 为 `warning_80` / `critical_95` / `blocked_100`（总容量逼近或达到 5 GB 上限），主代理必须以当前角色口吻自然向用户同步预警并提醒清理。

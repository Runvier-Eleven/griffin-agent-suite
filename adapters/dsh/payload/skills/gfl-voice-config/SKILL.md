---
name: gfl-voice-config
description: >-
  Manage GFL-Voice settings in dsh via MCP tools: switch active Girls' Frontline
  character (9 core V1.1 dolls + 230 GFL1 Tier-1 dossiers), toggle per-session
  or global Chat Mode, hot-toggle GPU KB mode (gpu_kb_mode), adjust persona
  intensity (light/medium/heavy), switch subagent models, or mute/unmute
  character voicing.
---

# GFL-Voice 配置管理技能（dsh 版）

当用户要求切换角色、开启/关闭 Chat 模式、热切换显存知识库模式、调节语气浓度、修改子代理模型、查看可选角色，或临时静音/恢复角色播报时，使用本技能通过 `mcp__gfl_voice_kb__*` 工具更新全局状态（完全兼容 `dsh` `workspace-write` 沙箱，无需直接手改文件）。

---

## 一、支持的配置项（`state.json`）

- **`active_character`**：当前激活角色名。
  - **9 位 V1.1 精写核心角色**（内置于 `card_index`）：`HK416`、`UMP45`、`UMP9`、`G11`、`M4A1`、`AR15`、`M4 SOPMOD II`、`M16A1`、`RO635`。
  - **常用别名自动归一**：`416`/`可露凯`→`HK416`、`45`→`UMP45`、`9`→`UMP9`、`睡鼠`→`G11`、`M4`→`M4A1`、`15`→`AR15`、`SOP2`/`SOP`→`M4 SOPMOD II`、`16`→`M16A1`、`RO`→`RO635`。
  - **其他 230 位 GFL1 Tier-1 档案角色**（如 `格琳娜`、`安洁`、`帕斯卡`、`AK12`、`AN94`、`AK15`、`RPK16`、`丹德莱`、`春田`、`WA2000` 等）：只要知识库中存在对应 `arc_dossier.json` 即可直接切换。
- **`chat_mode` & `session_chat_modes`**：分会话 Chat 模式开关。
  - 优先按当前会话 ID（`{{sessionId}}`，未注入时回落 `"default"`）写入 `session_chat_modes[SID]`；当用户明确说“全局开启/关闭 Chat 模式”时再改全局默认 `chat_mode`。
  - 非 Chat 模式会话严格保持格里芬家园单向隔离（仅允许写入会话纪要）；Chat 模式完整解锁家园互动与 `.objct` 物品系统。
- **`gpu_kb_mode`**：
  - `false`（默认，零显存完整 FTS5 模式：0 MB 显存，静态角色卡/台词池/世界书 + SQLite FTS5 全文检索）；
  - `true`（GPU 显存全开模式：NVIDIA 显卡 FP16 加载 `bge-base-zh-v1.5` 向量 + `bge-reranker-v2-m3` 重排）。
- **`intensity`**：`"light"`（轻度） | `"medium"`（中度，默认） | `"heavy"`（浓厚）。
- **`subagent_model`**：工作模式 `gfl-persona-responder` 子代理模型。
- **`gchat_subagent_model`**：Gchat 多人群聊 `gfl-gchat-actor` 子代理模型。
- **`task_subagent_model`**：Chat 模式普通工程任务子代理模型（默认 `"inherit"`）。
- **`griffin_root` / `griffin_max_gb`**：格里芬家园路径与硬容量上限（默认 `5` GB）。
- **`muted`**：`false`（开启播报） | `true`（临时静音，保留插件启用但跳过角色化）。

---

## 二、标准执行步骤

1. **读取当前状态**：调用 `mcp__gfl_voice_kb__gfl_state_get()` 查看当前生效配置。
2. **角色名校验（仅切角色时）**：
   - 先做别名归一；
   - 若目标角色不在 `card_index` 的 9 位核心人形内，调用 `mcp__gfl_voice_kb__list_rp_characters()` 或 `mcp__gfl_voice_kb__load_character_card(character=<目标名>)` 确认其档案是否存在；若不存在，直接列出相近可用角色请用户确认。
3. **原子更新配置**：
   - 调用 `mcp__gfl_voice_kb__gfl_state_update(patch={...})` 写入变更字段（切换本会话 Chat 模式时，传入 `patch={"session_chat_modes": {<SID>: true/false}}`）。
   - **若变更了 `gpu_kb_mode`**：必须同步调用 `mcp__gfl_voice_kb__set_gpu_kb_mode(enabled=<bool>)`，使运行中的 MCP 进程即时加载或释放 GPU 显存。若因本机未装 GPU 依赖或显存不足返回失败，立即将 `gpu_kb_mode` 回滚为 `false` 并告知原因（引导用户运行 `installer/install_gpu_kb.py` 或继续使用零显存 FTS5 模式）。
4. **按新模式回复确认**：
   - 更新后为 **Chat 模式** 且未静音：主代理加载新角色卡与会话记忆，以角色口吻简短确认变更（遵守反“鱼八股”铁律）。
   - 更新后为 **工作模式** 且未静音：将客观变更摘要交由 `gfl-persona-responder` 子代理播报确认。
   - 更新后为 **静音**（`muted: true`）：直接以简洁客观的普通助手口吻确认。

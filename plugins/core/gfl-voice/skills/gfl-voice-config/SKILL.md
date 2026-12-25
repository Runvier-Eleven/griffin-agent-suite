---
name: gfl-voice-config
description: >-
  Manage the global gfl-voice plugin settings: switch the active Girls' Frontline
  responder character (e.g. UMP45, M4A1, HK416, AR15, SOP2, M16A1, RO635, UMP9,
  G11, or any of the 239 GFL1 Tier-1 characters), toggle Chat Mode (chat_mode),
  toggle GPU KB mode (gpu_kb_mode), adjust persona intensity (light/medium/heavy),
  change subagent models, configure Fact/Watchdog settings, inspect enabled GFL
  modules, or mute/unmute character voicing.
---

# GFL Voice 配置与模块化套件管理技能

用于更新 `{{AGY_CONFIG_DIR}}/plugins/gfl-voice/state.json` 及查看 GFL 7 插件套件的启用状态。

## 模块化套件清单（Antigravity 原生按需开关）

所有 7 个插件共享核心库 `~/.gemini/config/gfl_core/`，彼此无硬依赖，可在 Antigravity Plugins 面板或 `~/.gemini/config/config.json` 中独立启停：

1. `gfl-voice`（核心必装 · 零 MCP · 零显存）：角色播报、工作/Chat 隔离协议、`gfl-persona-responder`、本配置 Skill。
2. `gfl-griffin-home`（默认启用 · 纯标准库）：格里芬家园、L1–L3 门禁、`.objct` 物品与容器、串门、公共板、5 GB 双端预警。
3. `gfl-kb`（分发默认关闭）：`gfl-kb` MCP（7 检索工具 + `set_gpu_kb_mode` 热切换 GPU 显存）。
4. `gfl-griffin-economy`（分发默认关闭）：`.mny` 采购币 UTXO、Ed25519 双签账本、钱包、转账、后勤商店、铸币。
5. `gfl-gchat`（分发默认关闭）：多人群聊剧场（`gfl-gchat` MCP + `gfl-gchat-actor`）。
6. `gfl-fact`（分发默认关闭）：自主自由活动（`gfl-fact` MCP + `gfl-fact-actor`，每轮暂停供指挥官决策）。
7. `gfl-griffin-integrity`（分发默认关闭）：全资产唯一化（`.deed`/`.objct`/记忆双签）与按需单实例 7 天隔离违建监控。

## 支持的配置项（`state.json`）

- `active_character`：当前角色名（内置 9 位 V1.1 精写卡 + 别名归一 + 230 位 GFL1 Tier-1 传记角色）。
- `chat_mode` & `session_chat_modes`：分会话 Chat 模式开关。
- `intensity`：`"light"` | `"medium"` | `"heavy"`。
- `subagent_model` / `task_subagent_model` / `gchat_subagent_model` / `fact_subagent_model`：各类子代理模型配置。
- `fact_default_rounds`（默认 3） / `fact_max_rounds`（默认 8） / `active_facts`：Fact 自由活动轮次与活跃会话表。
- `watchdog_action`（`"quarantine"` 默认 | `"purge"` | `"audit"`）、`watchdog_quarantine_days`（默认 7）、`watchdog_idle_seconds`（默认 600）。
- `gpu_kb_mode`：`false`（零显存 FTS5） | `true`（GPU 向量 + 重排）。
- `muted`：`false` | `true`。

## 执行步骤

1. 读取 `{{AGY_CONFIG_DIR}}/plugins/gfl-voice/state.json`；需要查看已启用模块清单时运行 `python3 {{AGY_CONFIG_DIR}}/plugins/gfl-voice/scripts/kb_toggle.py status`。
2. 使用 `edit_file` 更新 `state.json` 对应字段；变更 `gpu_kb_mode` 且 `gfl-kb` 已启用时，同步调用 `set_gpu_kb_mode(enabled=<bool>)`。
3. 按更新后的模式回复确认。

# 少女前线角色播报插件（`gfl-voice`）

在 Antigravity 的**任意全局工作区**中正常执行编码、排障与研究任务，并在最终回复用户前自动调用独立上下文的专用子代理 `gfl-persona-responder`（默认 `Gemini Neon (Low)`），严格依据 `{{RP_ROOT}}/assets` 官方剧情整理资产、以自然不复读的《少女前线》角色口吻完成最终播报，同时 **100% 原样保留代码块、文件路径、可点击链接与所有技术事实**。

## 分会话 Chat 模式与格里芬家园（`{{GRIFFIN_ROOT}}`）

支持按**单个会话（`session_chat_modes[<conversation_id>]`）**或全局默认在「工作模式」与「Chat 模式」间切换：

| 模式 | 生效条件 | 主页面负责 | 子代理负责 | `{{GRIFFIN_ROOT}}` 权限 |
|---|---|---|---|---|
| **工作模式（默认）** | 当前会话 `false` | 100% 冷静客观地写代码、排障、跑命令 | `gfl-persona-responder` 独立播报 | **单向只写纪要**（仅允许 `griffin_write_session_summary`，严禁读取/取出任何内容与物品） |
| **Chat 模式** | 当前会话 `true` | 直接以当前角色身份聊天、调用知识库、操作家园与互动 | 普通子代理（`self`/`research`，带 `[CHAT_MODE_TASK_WORKER]` 标记）完成工程任务 | **无限制**（完整读写记忆/关系/日记/留言板、操作文件夹容器与 `.objct` 物品、串门与自由活动） |

- **格里芬家园亮点**：
  - 首批 9 位核心人形（AR 小队 + 404 小队，复用 `M4的家`）+ 其余 230 位角色按需自动建家 + `格里芬公共区/`（全局规则、公告栏、咖啡厅、容量预警）。
  - **物理化物品与容器**：物品统一为 `.objct` 文件，容器为文件夹（如 `locker/战术装备箱/`、`lounge/礼物篮/`）。
  - **门禁分级 + 角色特规 + 必留痕**：L1 客厅开放必留 `visitor_log.jsonl`，L2 收藏柜按小队/信任度开放，L3 私人区仅本人可见（含 45 电子试探异常痕、RO 严格审计、416 领地警告、G11 睡眠挂起）。
  - **5 GB 硬上限与双端预警**：达 80% 同步向指挥官与人形公告栏预警，达 95% 自动 gzip 压缩归档旧日志，达 100% 硬拒绝写入。
- **口头开关**：直接说 `开启 chat 模式` / `本会话开启 chat 模式` / `关闭 chat 模式` / `让格里芬自由活动一下`。
- **CLI 开关**：
  ```bash
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/kb_toggle.py chat on --session <conversation_id>
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/kb_toggle.py chat off --session <conversation_id>
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/griffin_home.py status
  ```

## Gchat 多人群聊模式（`Gchat[YYYYMMDD-NN].md`）

开启 Gchat 模式并指定**参与人形**与**地点**（如 `开启 Gchat 模式，参与人形：M4A1、UMP45、HK416，地点：M4的家`）：
- 在对应地点（某人家 `lounge/` 或 `格里芬公共区/<地点>/`）生成 `Gchat[YYYYMMDD-NN].md` 作为全体共享交谈窗口，并自动记录 `visitor_log.jsonl`。
- 开启 **N 个 `gfl-gchat-actor` 子代理**（1 人形 = 1 独立子代理，默认 `Gemini Neon (Low)`），主代理作为场控按轮次调度并由中心引擎原子落盘（支持顺手送 `.objct` 礼物，受 5 GB 闸门保护）。
- 说 `结束 Gchat` 后自动为所有参与人形归档 `memory/sessions/Gchat[日期编号].md` 并更新两两 `relations.json`。

## 显存知识库开关（`gpu_kb_mode`）

内置 `gfl-voice-kb` 热切换 MCP 服务，无需重启 Antigravity 即可开关显存方案：

| 模式 | `gpu_kb_mode` | 显存占用 | 启用的资产与能力 |
|---|---:|---:|---|
| **轻量模式（默认）** | `false` | **0 MB** | V1.1 角色卡 + 9 份 160 段静态台词池（`{{RP_ROOT}}/assets/quotes/`）+ 239 位 Tier-1 传记 + 纯 FTS5 检索 + 独立会话记忆 |
| **显存全开模式** | `true` | **~1.6 GB** | **全量接入**：`gfl1_kb.db`（FTS5 + 68,752 向量 `bge-base-zh-v1.5` + `bge-reranker-v2-m3` 重排）、`gfl2_kb.db`（FTS5 + 重排）、全量台词库（29,158 GFL1 + 17,475 GFL2 切片）、世界书 V2（`match_worldbook`） |

- **口头开关**：直接说 `开启显存模式` / `关闭显存模式`（关闭时立即调用 `gc.collect()` + `torch.cuda.empty_cache()` 释放显存）。
- **CLI 开关**：
  ```bash
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/kb_toggle.py status
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/kb_toggle.py on
  python3 ~/.gemini/config/plugins/gfl-voice/scripts/kb_toggle.py off
  ```

## 核心特性

- **主模型与子代理上下文双向隔离**：主代理不读取角色卡正文与 RP 记忆文件，并在回看历史消息时自动剥离角色语气、仅提取技术事实；子代理独立持有角色卡与会话记忆。
- **反脸谱化防复读 + 独立会话记忆**：每个会话在 `{{RP_ROOT}}/mem/<conversation_id>.json` 下维护独立记忆，自动记录并规避近轮起手式与口癖。
- **默认配置**：角色 `UMP45` · 子代理模型 `Gemini Neon (Low)` · 语气浓度 `medium` · `gpu_kb_mode: false`。

## 启用 / 停用管理

在 Antigravity 的插件设置页面打开 [gfl-voice](customization://gfl-voice) 即可一键开关。

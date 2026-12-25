# 技术架构设计（Architecture）

本文档说明 Griffin Agent Suite 的核心工程架构：8 插件低耦合拆分、双向上下文隔离红线、格里芬家园 L1–L3 门禁与容量保护、Ed25519 双签 UTXO 经济与创世封存防伪，以及三层算力分层（Tier 0/1/2）设计。

---

## 1. 二级插件目录与共享内核设计

为避免单体巨型插件带来的工具膨胀、依赖耦合与显存常驻开销，套件被拆分为 **1 个共享纯标准库内核（`gfl_core/`）+ 一级核心插件（`plugins/core/`）+ 二级可选插件目录（`plugins/optional/`）**：

* **一级核心（`plugins/core/gfl-voice`）**：无 MCP Server，负责维护 `state.json`（分会话 `session_chat_modes`、角色选择、模型分层配置）、`/gfl-voice-config` Skill 与工作模式播报子代理 `gfl-persona-responder`。
* **二级可选插件（`plugins/optional/*`，由 `install.py` 动态扫描自动发现）**：
  * `gfl-griffin-home`：家园读写、L1–L3 门禁、`.objct` 物品与容器、信箱与公共区；
  * `gfl-griffin-economy`：采购币 UTXO 钱包、转账、验钞、国库拨款与后勤商店；
  * `gfl-griffin-facilities`：`.bud` 基础设施与个性化设施运营、文书与运营子代理；
  * `gfl-griffin-integrity`：`.deed` 地契、内容哈希双签、按需单实例违建巡检与隔离区；
  * `gfl-gchat`：多人群聊开房、中心原子落盘、散场记忆与关系沉淀；
  * `gfl-fact`：自主自由活动态势观测、每轮原子提交与封存归档；
  * `gfl-kb`：唯一可选外部依赖模块，承载 SQLite FTS5 + `sqlite-vec` + Cross-Encoder 重排。

> **安装平铺与零硬编码扩展**：仓库内按 `plugins/core/` 与 `plugins/optional/` 分层维护；通过 `install.py` 安装到用户目录（如 `~/.gemini/config/plugins/<plugin_name>`）时自动平铺展开，以完全兼容 Antigravity 宿主插件发现规范。新增任意可选插件只需放入 `plugins/optional/<name>/` 并提供 `plugin.json`，安装器二级菜单即刻自动识别。

**软降级能力探测（`gfl_core/capability.py`）**：模块间不硬编码强依赖。例如未启用 `gfl-griffin-economy` 时，`griffin_fact_observe` 返回的 `allowed_actions` 会自动剔除 `shop_buy` 与 `transfer`；未启用 `gfl-kb` 时，角色播报与 Chat 模式自动回退至纯静态角色卡 + 声纹池，零显存运行。

---

## 2. 工作模式 / Chat 模式双向上下文隔离红线

AI 编程助手集成角色扮演的最大痛点是 **人设污染编码推理** 或 **长上下文导致重复脸谱化**。本套件通过严格的双向隔离彻底解决该问题：

```mermaid
flowchart LR
    subgraph Work["工作模式（chat_mode: false）"]
        W1["主代理（主力模型）<br/>零角色卡 / 零 RP 记忆<br/>100% 冷静客观写代码"]
        W2["结构化事实草稿<br/>结论 + 代码块 + 路径 + tone_context"]
        W3["gfl-persona-responder<br/>（轻量模型独立上下文）<br/>读角色卡 + 防复读记忆"]
        W1 --> W2 --> W3
    end

    subgraph Chat["Chat 模式（chat_mode: true）"]
        C1["主代理（直接扮演角色）<br/>完整家园 / 知识库互动"]
        C2["[CHAT_MODE_TASK_WORKER]<br/>去角色化纯技术任务书"]
        C3["普通工程子代理<br/>忽略全部 RP 规则<br/>只返回结构化技术事实"]
        C1 --> C2 --> C3 --> C1
    end
```

1. **工作模式单向隔离**：
   * 主代理严禁读取角色卡、传记、RP 记忆或家目录私人数据；回看历史消息时自动剥离情绪修饰，仅提取技术结论；
   * 对格里芬家园实行**单向只写红线**：仅允许调用 `griffin_write_session_summary` 写入会话纪要，严禁读回任何记忆或 `.objct` 物品；
   * `gfl-persona-responder` 独立维护 `mem/<conversation_id>.json`，记录 `recent_openings`、`recent_tropes_used` 与 `next_turn_avoid`，强制打破机械复读。
2. **Chat 模式反向隔离**：
   * 遇到编码、改文件、排障、运行命令等真实工程任务时，主代理将任务剥离所有角色措辞，首行冠以 `[CHAT_MODE_TASK_WORKER]` 派发给普通工作子代理；
   * 收到标记的子代理跳过全部角色规则，客观交付结构化结果，再由主代理以角色口吻自然汇报并 **100% 原样保留代码块、命令与文件路径**。

---

## 3. 格里芬家园 L1–L3 门禁与持久化模型

核心实现位于 `gfl_core/griffin_home.py`，所有跨家操作均经过中心引擎校验与 `fcntl.flock` 文件锁保护：

### 3.1 目录分层与三级门禁
每个角色目录 `<角色名>的家/` 按隐私级别划分为三层：

| 门禁级别 | 目录范围 | 访问策略 | 留痕与特规 |
|---|---|---|---|
| **L1（公共接待）** | `lounge/`、`house_rules.md` | 默认允许串门、留言与放礼物 | 强制追加 `visitor_log.jsonl` 访客记录 |
| **L2（受控收藏）** | `locker/`（`.objct` 物品与文件夹容器） | 同小队成员或达到信任度阈值方可查看/取放 | 越权访问直接拦截并记录 |
| **L3（私人核心）** | `private/`、`wallet/`、`memory/`、`relations/` | **仅主人本人可读写** | 严禁泄露至公共实录（如 Fact 公共记录仅写非泄密摘要）；支持特定角色的电子试探告警（`[ANOMALOUS_SIGNAL]`）、严格审计等个性化家规 |

### 3.2 `.objct` 物理物品与 5 GB 双端容量保护
* **物品与容器**：物品以轻量 JSON `.objct` 文件表示，容器即文件夹（如 `locker/战术装备箱/`、`lounge/礼物篮/`），转移与赠礼均通过原子移动并追加流转链完成。
* **5 GB 硬上限**：每次写入前递归统计总字节数——达到 **80%** 触发 `warning_80` 双端预警（写入 `容量预警.json` 与 `公告栏.md` 并由角色自然提醒用户）；达到 **95%** 触发 `critical_95` 并自动 gzip 归档历史日志；达到 **100%** 硬拦截返回 `QUOTA_EXCEEDED`。

---

## 4. Ed25519 UTXO 经济与创世封存防伪

### 4.1 采购币 UTXO 与纯 Python Ed25519（`griffin_economy.py` & `ed25519_pure.py`）
* **零第三方密码学依赖**：内置纯 Python Ed25519 实现，无需安装 OpenSSL C 扩展即可在任意 Linux / macOS / Windows 环境完成密钥生成、签名与验签。
* **UTXO `.mny` 票据**：每张货币票据包含唯一面额、归属钱包、发行方与接收方双签元数据，以及指向 `_meta/economy/chain.jsonl` 哈希链的防双花记录。
* **防伪拦截**：任何手搓假钞、篡改金额、复制双花或越权归属均可被 `griffin_verify_mny` 识别拦截；支付与国库拨款遵循手动签发原则，禁止基础设施自动增发。

### 4.2 全资产唯一化、创世封存与按需违建巡检
* **`.deed` 地契与非侵入双签（`griffin_registry.py`、`griffin_genesis_seal.py`）**：合法目录持有 Ed25519 签名 `.deed` 地契；物品持有唯一 `asset_id` 与流转链；记忆、日记与已归档的 `Gchat*.md` / `Fact*.md` 通过注册表记录内容哈希并标记 `immutable: true`。
* **按需单实例违建监控（`griffin_watchdog.py`）**：不安装系统常驻后台服务，按需拉起单实例巡检（空闲超时自动退出）。一旦检测到绕过 MCP 手工创建的目录/文件或克隆物品（`UNREGISTERED_DIR` / `UNREGISTERED_FILE` / `CLONE_DETECTED`），自动移入 7 天隔离区（`_meta/quarantine/`）等待审计或恢复。

---

## 5. 设施体系（`.bud`）与三层算力分层（Model Tiering）

为防止高阶推理模型的 Token 浪费在确定性结算或机械文书上，套件引入严格的三层算力分层架构：

| 算力层级 | 负责组件 | 执行方式与成本 | 典型场景 |
|---|---|---|---|
| **Tier 0 · 确定性引擎** | `gfl_core/*.py`（纯 Python） | **0 Token**，毫秒级确定性执行 | Ed25519 验签、UTXO 转账、基础设施回收汇率（默认 `0.65`）与国库余额校验（不足返回 `TREASURY_INSUFFICIENT`）、工厂配方扣减与冷却、违建巡检 |
| **Tier 1 · 低级模型层** | `gfl-clerk-worker` 子代理 / `low_tier_llm.py` | 轻量模型（默认 `flash_lite`）或可选免费 CLI / OpenAI 兼容 API（不可达时自动降级确定性模板） | 会话纪要客观压缩、Fact/Gchat 关系增量表提取、违建审计摘要、工厂/商店例行报表 |
| **Tier 2 · 心智交互层** | 主对话模型、`gfl-gchat-actor`、`gfl-fact-actor`、`gfl-facility-operator` | 主力 / 轻量对话模型（按 `state.json.model_tiers` 配置） | Chat 深度对话、多人群聊与自由活动、个性化 `.bud` 设施（`allow_doll_will: true`，如 `M16的酒商店.bud`）的自主接待、定价与定制附言 |

通过上述分层，**“规则不可违背的结算归 Tier 0，机械汇总归 Tier 1，人格与情感互动归 Tier 2”**，在保证系统严谨防作弊的同时显著降低日常运行 Token 成本。

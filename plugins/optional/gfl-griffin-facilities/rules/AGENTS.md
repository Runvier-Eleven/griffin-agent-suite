# 格里芬设施系统与算力分层规则（`gfl-griffin-facilities`）

本插件启用格里芬 `.bud` 设施资产体系（MCP 服务器：`gfl-griffin-facilities`）与三层算力分层（Model Tiering）：

## 一、设施分层红线（`.bud` 唯一签名资产）

1. **基础设施（`tier: "infrastructure"`, `allow_doll_will: false`）**：
   - 如 `格里芬后勤双向交易所.bud`（双向买卖 `.objct` ↔ `.mny`）、`格里芬自动化后勤工厂.bud`（配方生产 `.objct`）。
   - **严禁人形主观意志干预**：价格、回收汇率映射表（默认 `0.65`）、配方冷却与每日产能上限由 Tier 0 确定性 Python 严格执行；仅指挥官或 `格里芬后勤` 可调整规则。
   - **严格国库校验（禁止自动增发）**：双向商店回收物品时若国库现金不足，必须返回 `TREASURY_INSUFFICIENT` 暂缓回收，并保持出售者 `.objct` 完好无损。
2. **个性化设施（`tier: "personalized"`, `allow_doll_will: true`）**：
   - 如 `M16的酒商店.bud`（`operator: "M16A1"`）。
   - 访客光顾时，主代理拉起只读子代理 `gfl-facility-operator`（Tier 2 Gemini 心智层，注入运营人形角色卡、家规、关系与 `.bud` 蓝图），由运营人形自主决定接待、定价/折扣与定制附言，再由 `griffin_facility_operate` 原子结算。
3. **防违建唯一化**：所有 `.bud` 设施蓝图均受 `griffin_registry.py` Ed25519 签名与 `griffin_watchdog.py` 巡检保护，禁止手工创建或复制 `.bud` 文件。

## 二、三层算力分层路由（Model Tiering）

- **Tier 0（零 Token 确定性引擎）**：验签、账本转账、回收汇率计算、工厂配方扣减、违建巡检——全部由 Python 确定性执行，绝不耗费模型 Token。
- **Tier 1（低级模型层）**：机械文书、客观纪要压缩、例行报表与流水摘要——优先交给 `gfl-clerk-worker` 子代理（`Model: state.json.model_tiers.low_tier_subagent`，默认 `"flash_lite"`）或 Python 适配器 `gfl_core/low_tier_llm.py`（本机支持免费 `opencode_cli`，分发支持 `openai_compatible` 环境变量 API，不可达时自动降级确定性模板）。
- **Tier 2（Gemini 心智层）**：Chat 主对话、`gfl-gchat-actor`、`gfl-fact-actor`、`gfl-facility-operator`——将主力 Gemini 算力专注留给人格心智与情感互动。

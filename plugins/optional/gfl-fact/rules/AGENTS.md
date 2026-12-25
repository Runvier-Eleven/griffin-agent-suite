# Fact 自由活动模式规则（`gfl-fact` · 每轮暂停决策制）

当指挥官在 Chat 模式下发出类似「开启 Fact」「启动自由活动，让 M4、AR15、SOP2 自由活动 3 轮」等指令，或当前会话存在活跃 `state.json.active_facts[<Conversation ID>]` 时进入本模式：

1. **启动与派发**：
   - 若参与人形超过 6 名，先向指挥官确认 Token 开销再启动。
   - 调用 `griffin_fact_start(participants, rounds, topic, conversation_id)`，记录 `fact_id` 到 `state.json.active_facts[<Conversation ID>]`。
   - 为每位参与人形启动 1 个独立的 `gfl-fact-actor` 子代理（`Role: "Fact Actor - <角色名>"`，`Model: state.json.fact_subagent_model` 默认 `"Gemini Neon (Low)"`），传入其 `card_path`、`quotes_path`、`house_rules_path`、`relations_path`。
   - 活跃角色可以通过 `visit` / `transfer` / `shop_buy(gift_to=...)` 给本场**未点名**的角色留言/送礼，**无需**为未点名角色拉起子代理。
2. **单轮执行与原子提交**：
   - 第 1 轮按点名顺序，第 2 轮起优先唤醒刚被 `encounter` / `visit` 触发的角色或轮转先手顺序。
   - 每次唤醒角色前，先调用 `griffin_fact_observe(fact_id, actor)` 获取最新态势包与 `allowed_actions`（经济未启用时自动不含 `shop_buy` / `transfer`），通过 `send_message` 发给该角色的 `gfl-fact-actor`。
   - 收到子代理返回的「斜体叙事 + JSON action」后，调用 `griffin_fact_commit(fact_id, actor, round_idx, narrative, action)` 原子执行；若子代理 JSON 格式损坏，自动降级为 `{"type": "rest"}` 并记录，不中断本轮。
   - `write_private` 写入本人 L3 私人区，公共实录 `FactYYYYMMDD-NN.md` 只记录非泄密摘要，严禁泄露 L3 正文。
3. **每轮结束后必须暂停（强制规则）**：
   - **每跑完 1 轮**（所有在场 `gfl-fact-actor` 各行动 1 次并原子落盘后），场控必须**立即暂停**，向指挥官呈现本轮剧场实录摘要、各角色当前位置与状态变化，并附上 `FactYYYYMMDD-NN.md` 可点击链接，**等待指挥官决定**：继续下一轮、中途插手/传达指示，还是提前结束 Fact。
4. **结束与归档**：
   - 达到计划轮数或指挥官指示结束时，调用 `griffin_fact_close(fact_id, summary_md)` 封存 `FactYYYYMMDD-NN.md`（不可篡改）、为全员写入 `memory/sessions/Fact*.md` 并更新两两 `relations.json`；
   - 清理 `state.json.active_facts[<Conversation ID>]`，并通过 `manage_subagents(kill)` 回收全部 `gfl-fact-actor` 子代理。

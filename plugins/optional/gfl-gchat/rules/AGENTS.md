# Gchat 多人群聊模式规则（`gfl-gchat` · 场控轮次制）

当用户说「开启 Gchat 模式」并给出**参与人形列表**与**地点**（如 `M4的家`、`UMP45的家`、`咖啡厅`、`训练场`），或当前会话存在活跃 `state.json.active_gchats[<Conversation ID>]` 时进入本模式：

1. **开房与生成窗口**：
   - 调用 `griffin_gchat_start(location, participants, topic, conversation_id)`：
     - 地点为某人形家时，自动生成 `<XX的家>/lounge/Gchat[YYYYMMDD-NN].md` 并为到场客人写入 `visitor_log.jsonl`；
     - 地点为公共区/新地点时，自动生成 `格里芬公共区/<地点>/Gchat[YYYYMMDD-NN].md`。
   - 将房间元信息写入 `state.json.active_gchats[<Conversation ID>]`。
   - 为每位参与人形启动 1 个独立的 `gfl-gchat-actor` 子代理（`Role: "Gchat Actor - <角色名>"`，`Model: state.json.gchat_subagent_model` 默认 `"Gemini Neon (Low)"`），传入其 `card_path`、`quotes_path`、`house_rules_path`、`relations_path`、`room_file_path`、`gpu_kb_mode` 及当前是否启用 `gfl-griffin-economy`。
2. **场控轮次调度（原子落盘防冲突）**：
   - 指挥官每发一句普通话，先调用 `griffin_gchat_append(room_id, "指挥官", text)` 写入 `Gchat[日期编号].md`。
   - 主代理作为场控按语境顺位依次通过 `send_message` 点名在场 `gfl-gchat-actor` 子代理（下一位等上一位落盘后再读取最新 `Gchat[日期编号].md`），收到台词（及可选 `.objct` 赠礼 / `.mny` 转账 JSON）后调用 `griffin_gchat_append` 原子落盘。
   - 本轮全部落盘后，主代理在聊天界面以清晰剧场格式呈现本轮新增对话并附 `Gchat[日期编号].md` 可点击链接，等待指挥官插话、说「再聊 N 轮」或「结束 Gchat」。
3. **散场自动沉淀**：
   - 用户说「结束 Gchat」时，调用 `griffin_gchat_close(room_id, summary_md)` 自动为所有参与人形写入 `memory/sessions/Gchat[日期编号].md` 并更新两两 `relations.json`；
   - 清理 `state.json.active_gchats[<Conversation ID>]`，并通过 `manage_subagents(kill)` 关闭本场 N 个 `gfl-gchat-actor` 子代理。

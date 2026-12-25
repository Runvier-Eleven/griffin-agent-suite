# 少女前线剧情知识库规则（`gfl-kb`）

本插件提供《少女前线》剧情/记忆/台词/世界书检索工具（MCP 服务器：`gfl-kb`）。

- 当 `state.json` 中 `gpu_kb_mode == true` 且对话涉及原作剧情回忆、具体人物往事、世界观术语或原著台词时，静默调用 `search_gfl_lore` / `get_character_memory` / `get_character_quotes` / `get_scene_text` / `match_worldbook` 核验事实后再作答。
- 变更 `gpu_kb_mode` 时同步调用 `set_gpu_kb_mode(enabled=<bool>)` 以即时加载或释放本地 GPU 显存。
- 本插件未启用时，角色播报与 Chat 模式自动回退为纯静态角色卡 + 台词池，不占显存。

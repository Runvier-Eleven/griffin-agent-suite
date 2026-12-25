# GFL 嵌入式混合知识库跨机部署指南

本服务包为**单文件 SQLite**（FTS5 中文 bigram/英文混合索引 + 可选 sqlite-vec 向量），
默认 `EMBED_PROVIDER=fts_only` 仅依赖 Python 3 标准库；`gfl1` 与 `gfl2` 分库独立。

## 1. 生成切片与 FTS-only 基础库（任意机器，零重依赖）

```bash
cd data-pipeline
python3 scripts/build_kb_chunks.py --game all
python3 scripts/kb_service/ingest.py --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db --fts-only
python3 scripts/kb_service/ingest.py --game gfl2 --input-dir data/kb_export/gfl2 --db-path data/kb_export/gfl2_kb.db --fts-only
python3 scripts/kb_service/test_kb.py
```

## 2. 在高配台式机 / API 环境补建向量索引（可选）

安装依赖：

```bash
pip install sqlite-vec
# 本地模型通道（任选）：
pip install sentence-transformers torch
```

### 2.1 本地模型（例如 BAAI/bge-m3）一行命令补建

```bash
cd data-pipeline && EMBED_PROVIDER=local EMBED_MODEL=BAAI/bge-m3 python3 scripts/kb_service/ingest.py --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db --with-embeddings
cd data-pipeline && EMBED_PROVIDER=local EMBED_MODEL=BAAI/bge-m3 python3 scripts/kb_service/ingest.py --game gfl2 --input-dir data/kb_export/gfl2 --db-path data/kb_export/gfl2_kb.db --with-embeddings
```

### 2.2 OpenAI 兼容接口 / 局域网 Ollama / vLLM

```bash
export EMBED_PROVIDER=openai_compat
export EMBED_BASE_URL=http://192.168.1.10:8000/v1
export EMBED_API_KEY=optional-key
export EMBED_MODEL=bge-m3
python3 scripts/kb_service/ingest.py --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db --with-embeddings
python3 scripts/kb_service/ingest.py --game gfl2 --input-dir data/kb_export/gfl2 --db-path data/kb_export/gfl2_kb.db --with-embeddings
```

`ingest.py` 按 `content_hash` 幂等增量：已存在且 hash 相同的 chunk 会跳过；对已有
FTS-only 库运行 `--with-embeddings` 会自动为缺少向量的记录补建 `chunks_vec`。
检索时 FTS5 BM25 与向量排名通过 RRF（Reciprocal Rank Fusion）融合。

## 3. 拷贝单文件库到 ThinkPad T440p

```bash
# 在高配机（源端）执行：
scp data/kb_export/gfl1_kb.db data/kb_export/gfl2_kb.db user@thinkpad:/opt/gfl_kb/

# ThinkPad 只需 Python 3 标准库即可提供 FTS5 MCP 服务；
# 若 .db 中已含 chunks_vec 向量表，服务端需 pip install sqlite-vec 并设置相同 EMBED_PROVIDER。
```

ThinkPad 上只需同步 `scripts/kb_service/` 与两个 `.db` 文件即可，无需携带 126 MiB 原始语料。

## 4. 启动 FastAPI HTTP 服务

```bash
pip install fastapi uvicorn   # 仅 api_server.py 需要
export KB_DB_GFL1=/opt/gfl_kb/gfl1_kb.db
export KB_DB_GFL2=/opt/gfl_kb/gfl2_kb.db
python3 scripts/kb_service/api_server.py --host 127.0.0.1 --port 8765
```

常用接口：

```bash
curl http://127.0.0.1:8765/v1/health

curl -X POST http://127.0.0.1:8765/v1/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"UMP45","game":"gfl1","top_k":5,"max_timeline_order":500}'

curl -X POST http://127.0.0.1:8765/v1/character/memory \
  -H 'Content-Type: application/json' \
  -d '{"character":"莱妮","game":"gfl2","query":"指挥官","top_k":5}'

curl -X POST http://127.0.0.1:8765/v1/character/style \
  -H 'Content-Type: application/json' \
  -d '{"character":"莱妮","game":"gfl2","query":"","top_k":10}'
```

## 5. 接入 MCP Server（stdio）

`mcp_server.py` 仅用标准库，命令行直接启动即可（JSON-RPC 2.0，逐行 JSON）：

```bash
python3 scripts/kb_service/mcp_server.py
```

MCP 客户端配置示例（OpenCode / Cursor / Cline / 兼容 MCP 的 SillyTavern 插件）：

```json
{
  "mcpServers": {
    "gfl-kb": {
      "command": "python3",
      "args": ["/opt/gfl_kb/scripts/kb_service/mcp_server.py"],
      "env": {
        "KB_DB_GFL1": "/opt/gfl_kb/gfl1_kb.db",
        "KB_DB_GFL2": "/opt/gfl_kb/gfl2_kb.db"
      }
    }
  }
}
```

暴露工具：

- `search_gfl_lore`：通用剧情/设定检索（支持 `game/view/category/speakers/primary_character/max_timeline_order/top_k`）。
- `get_character_memory`：仅返回 `view=character_memory` 且 `primary_character=指定角色` 的亲历记忆（防 RP 全知 OOC）。
- `get_character_quotes`：返回该角色 `view=character_style` 的高辨识度台词样例。

## 6. SillyTavern 调用示例

1. **MCP 方式**：在 SillyTavern 的 MCP/工具扩展中按上方 JSON 添加 `gfl-kb`，角色卡世界书或提示词中调用
   `get_character_memory(character="莱妮", max_timeline_order=当前进度)` 与
   `get_character_quotes(character="莱妮", top_k=8)`；剧情考据调用 `search_gfl_lore`。
2. **HTTP 方式**：在扩展/脚本中请求 `POST http://127.0.0.1:8765/v1/character/memory`，将返回的
   `results[].text`（含 `[作品: ... | 类型: ...]` 锚定头）注入上下文，并用 `max_timeline_order`
   防止剧透。

## 7. 常用环境变量

| 变量 | 说明 | 默认 |
|---|---|---|
| `EMBED_PROVIDER` | `fts_only` / `openai_compat` / `local` | `fts_only` |
| `EMBED_BASE_URL` | OpenAI 兼容 `/embeddings` 服务地址 | 无 |
| `EMBED_API_KEY` | API Key（本地服务可空） | 无 |
| `EMBED_MODEL` | Embedding 模型名 | `text-embedding-3-small` / `BAAI/bge-m3` |
| `KB_DB_GFL1` / `KB_DB_GFL2` | 两个单文件 DB 路径 | `data/kb_export/*_kb.db` |

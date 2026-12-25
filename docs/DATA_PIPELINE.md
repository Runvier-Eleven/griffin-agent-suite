# 数据管线与 4GB 显存本地 RAG 构建指南（`data-pipeline/`）

> **文档目的**：完整记录如何从自备的《少女前线》剧情文本语料（剧情与角色元数据来源：[Elmo Library](https://elmolibrary.com/)）出发，经由 8 个可复现阶段，构建结构化语料 IR、人物传记、SillyTavern V2 世界书、V1.1「轻灵魂」角色卡、原著声纹池，以及适配 **4 GB VRAM** 的本地混合检索 + Cross-Encoder 重排知识库，并最终接入 Griffin Agent Suite 的 8 插件体系。

---

## 0. 总体数据流与工程前提

### 0.1 八阶段全链路数据流

```mermaid
flowchart LR
    Raw["自备原始剧情合集<br/>EPUB/PDF/多语TXT"] --> S1["阶段1: 程序化清洗<br/>clean_corpus.py<br/>SHA-256 锁定"]
    S1 --> S2["阶段2: 分库结构化 IR<br/>parse_corpus.py<br/>GFL1/GFL2 隔离建档"]
    S2 --> S3["阶段3: 说话人推测<br/>resolve_speakers.py<br/>6级规则链"]
    S3 --> S4["阶段4: 角色别名合并<br/>merge_characters.py<br/>4类信号 + 审核"]
    S4 --> S5["阶段5: Map-Reduce 摘要<br/>summarize + timelines<br/>单元总纲 + Tier-1 传记"]
    S4 --> S7["阶段7: 本地混合知识库<br/>SQLite FTS5 + sqlite-vec<br/>+ bge-reranker-v2-m3"]
    S5 --> S6["阶段6: V2 世界书<br/>& V1.1 轻灵魂角色卡<br/>立绘 + 声纹池 + PNG"]
    S6 --> S8["阶段8: 8 插件模块化部署<br/>Griffin Agent Suite"]
    S7 --> S8
```

### 0.2 软硬件环境与四大工程红线

* **基础依赖（阶段 1～6）**：仅需 **Python 3.10+** 标准库（仅阶段 6 的 PNG 打包需要 `Pillow`）。阶段 5 的批量 LLM 摘要通过本机 CLI 或兼容 API 并发调用，支持断点续跑。
* **向量与重排依赖（阶段 7，可选 GPU 加速）**：`torch`（CUDA）、`sentence-transformers`、`sqlite-vec`、`numpy`（清单见 `data-pipeline/kb_service/requirements.txt`）。
  * 实测最低显存：**4 GB VRAM**（如 RTX 3050 Ti Laptop），双模型 FP16 常驻显存仅约 **1,651 MiB**。
* **四大工程红线**：
  1. **原始语料只读不可变**：清洗后保留的 `.txt` 文件以 SHA-256 锁定，后续所有派生流程绝不回写原文件。
  2. **不同作品严格分库**：`gfl1` 与 `gfl2` 的 IR、角色目录、别名表与 SQLite 知识库彻底隔离，防止跨时代串戏。
  3. **三段式安全闭环**：清洗、解析、推测、合并脚本统一遵循 `--dry-run` / `--discover` → `--execute` → `--verify`，异常即中止。
  4. **大容量资产与缓存隔离**：建议在独立工作目录 `$WORK_DIR`（如 `~/griffin_workspace`）中存放原始语料、虚拟环境 `.venv_kb`、HuggingFace 缓存与 SQLite 库，通过 `HF_HOME`、`PIP_CACHE_DIR`、`TMPDIR` 避免占满系统分区。

以下所有命令假设仓库位于 `$REPO_DIR`（例如 `~/griffin-agent-suite`），你的数据处理工作目录为 `$WORK_DIR/corpus`（内含原始文本与输出目录 `data/`、`output/`）。

---

## 阶段 1：原始语料程序化清洗与 SHA-256 基线锁定

**脚本**：`data-pipeline/scripts/clean_corpus.py`（纯 Python 标准库）

### 1.1 清洗原则与过滤规则
* **原始语料与元数据来源**：剧情与角色元数据来源为 [Elmo Library](https://elmolibrary.com/)，请先将语料按下方三级目录结构准备至 `$WORK_DIR/corpus`。
* **目录结构校验**：严格校验三级路径 `<game>/<unit_id>/<unit_id>.<suffix>`，发现符号链接、层级异常或未知后缀时记为 `unmatched` 并拒绝执行。
* **长后缀优先匹配**（防止 `.ja-en.txt` / `.cn-en.txt` 被短后缀误判）：
  * **清理**：`.ja-en.txt`、`.ko-en.txt`、`.ja.txt`、`.ko.txt`、`.pdf`、`.epub`
  * **保留**：`.cn-en.txt`、`.cn.txt`、`.en.txt`

### 1.2 执行与校验

```bash
cd "$WORK_DIR/corpus"

python3 "$REPO_DIR/data-pipeline/scripts/clean_corpus.py" --dry-run   # 1) 预览统计与异常检测（0 删除）
python3 "$REPO_DIR/data-pipeline/scripts/clean_corpus.py" --execute   # 2) 初始化派生目录并执行清理
python3 "$REPO_DIR/data-pipeline/scripts/clean_corpus.py" --verify    # 3) 校验零残留/非空/UTF-8，生成 SHA-256 基线
```

* **参考基准**：典型全量合集约 `3,462` 文件（~1.39 GiB）→ 保留约 `670` 个 TXT（~126 MiB），基线落盘至 `data/ir/raw_manifest_sha256.json`。

---

## 阶段 2：GFL1 / GFL2 分库结构化解析（IR）与角色档案初建

**脚本**：`data-pipeline/scripts/parse_corpus.py`（纯 Python 标准库）

### 2.1 解析与规范化规则
1. **分库产出（`data/ir/{gfl1,gfl2}/`）**：
   * `manifest.json`：按 `timeline_order` 升序排列的单元清单（分段编码：`main=0`、`event=10000`、`doll=20000`、`side=30000`、`other=40000`，单元间隔 `10`，供后续知识库实现“防剧透时间锁”）。
   * `scenes_cn.jsonl` / `scenes_en.jsonl`：逐场景结构化对话流，每条 turn 区分 `dialogue` 与 `narration`。
   * `bilingual_speaker_map.json` 与 `speaker_stats.json`：中英说话人对齐映射与频次统计。
2. **文本规范化**：
   * 纯旁白统一规范为 `*...*`；抽离台词内嵌括号动作；
   * 标记 `is_system_tip=true`（系统提示）与 `is_missing_translation=true`（缺译占位），避免污染角色语料；
   * 将特殊玩家占位符（如 `###`）规范为 `指挥官` / `Commander`，同时原样保留 `speaker_raw`。
3. **角色档案准入（`data/characters/{gfl1,gfl2}/<角色名>/`）**：
   * 具名且 `dialogue_turns >= 5` 且含有效中文台词的角色自动建档，生成 `profile_raw.json`、`speeches.jsonl`、`experiences.jsonl`、`experiences.md`；
   * 匿名/泛指标签（`???`、`士兵`、`路人`、`系统` 等）归入 `_unassigned_speakers.json`；
   * 角色专属剧情单元无条件建档。

### 2.2 执行与校验

```bash
python3 "$REPO_DIR/data-pipeline/scripts/parse_corpus.py" --execute
python3 "$REPO_DIR/data-pipeline/scripts/parse_corpus.py" --verify
```

---

## 阶段 3：未知说话人六级规则链推测

**脚本**：`data-pipeline/scripts/resolve_speakers.py`（纯 Python 标准库）

### 3.1 六级规则链（宁缺毋滥）
针对 `???`、`未知对象`、`M4A1？`、`格琳娜的声音` 等未确定标签，不改写 `speaker_raw`，而是写入 `speaker_resolved`、`speaker_resolution_confidence`、`speaker_resolution_evidence` 与审计日志 `speaker_resolution_log.jsonl`：

1. `suffix_strip`（`high`）：剥离尾部 `？` / `??` / `的声音` 后精确命中已知角色；
2. `self_intro_or_next_turn_reveal`（`high`）：标签末次发言后 3 条内紧接首次登场的唯一角色；
3. `vocative_address`（`high`/`medium`）：±1～2 轮内他人明确呼唤唯一已知角色；
4. `narration_attribution`（`medium`）：邻接旁白明确归因发声者；
5. `personal_story_titular`（`medium`）：单人专属剧情中仅指挥官与目标标签二人时归因主角；
6. `fallback_unknown`（`unknown`）：多候选冲突或证据不足一律回退，纯占位符标为 `未知`。

> 仅 `high` 与 `medium` 置信度结果会更新 `speaker_norm` 并刷新至对应角色档案（保留 `inferred_from_raw` 溯源字段）。

### 3.2 执行与校验

```bash
python3 "$REPO_DIR/data-pipeline/scripts/resolve_speakers.py" --dry-run   # 可选预览
python3 "$REPO_DIR/data-pipeline/scripts/resolve_speakers.py" --execute
python3 "$REPO_DIR/data-pipeline/scripts/resolve_speakers.py" --verify
```

---

## 阶段 4：角色别名发现与自动化合并

**脚本**：`data-pipeline/scripts/merge_characters.py`（纯 Python 标准库）

### 4.1 发现—审核—合并闭环
1. **候选聚类（`--discover`）**：基于 4 类信号输出 `alias_candidates.json`：
   * `punct_case`：大小写/连字符/空格差异（如 `AK12` vs `AK-12`）；
   * `shared_en`：双语映射共享同一英文名（如 `莫辛纳甘` vs `M1891`）；
   * `affix_mod`：心智升级后缀/简称/职务称谓（如 `M4A1Mod` → `M4A1`）；
   * `fuzzy_sim`：高字面相似度且无同场冲突。
2. **人工 / AI 审核**：核对英文名、出场章节与台词样本，严防误合并（如 `AK12 ≠ AK15`、`FN-49 ≠ FN-57`），将确认映射写入 `data/ir/{gfl1,gfl2}/character_alias_map.json`。
3. **自动合并（`--execute`）**：统一改写 IR 的 `speaker_norm`、重算统计、合并角色目录并生成 `merge_audit.json`。

### 4.2 执行与校验

```bash
python3 "$REPO_DIR/data-pipeline/scripts/merge_characters.py" --discover
# 审核 alias_candidates.json 并写入 data/ir/{gfl1,gfl2}/character_alias_map.json
python3 "$REPO_DIR/data-pipeline/scripts/merge_characters.py" --execute
python3 "$REPO_DIR/data-pipeline/scripts/merge_characters.py" --verify
```

---

## 阶段 5：Map-Reduce 批量摘要、原文溯源与 239 位 Tier-1 传记

**核心脚本**（均位于 `data-pipeline/scripts/`）：
* `summarize_sections.py`：Layer 1 Map，小节级结构化摘要；
* `build_scene_source_map.py`：只读扫描，为每条 `scene_id` 补齐原始 `.cn.txt` 精确起止行号；
* `build_story_timeline.py`：Layer 2A Reduce，聚合单元总纲与全剧情编年史；
* `build_char_timelines.py`：Layer 2B Project & Reduce，零成本投影全角色经历线，并对 **239 位 Tier-1 核心角色**合成 `biography.md` 与 `arc_dossier.json`。

### 5.1 工程实践建议
* **先试点再全量**：先抽 1–2 个单元与 2 个角色验证 Prompt 与输出结构，通过后再开启并发（如 `--workers 12`）。
* **断点续跑**：结果按 `scene_id` / `unit_id` 增量落盘 JSONL，中断重跑自动跳过已完成项。
* **零成本投影**：先用纯程序将小节摘要按出场角色投影为每个人的 `timeline_raw.jsonl`（0 Token），再只对高出场/高台词量的 Tier-1 角色调用 LLM 合成传记。

### 5.2 执行命令（以 GFL1 为例）

```bash
# 1) Layer 1：并发生成全量小节摘要
python3 "$REPO_DIR/data-pipeline/scripts/summarize_sections.py" --game gfl1 --workers 12

# 2) 建立 scene_id -> 原始文本精确起止行号索引
python3 "$REPO_DIR/data-pipeline/scripts/build_scene_source_map.py"

# 3) Layer 2A：聚合单元总纲与全剧情编年史
python3 "$REPO_DIR/data-pipeline/scripts/build_story_timeline.py" --game gfl1 --workers 8

# 4) Layer 2B：程序投影 + 合成 239 位 Tier-1 角色传记与 arc_dossier.json
python3 "$REPO_DIR/data-pipeline/scripts/build_char_timelines.py" --game gfl1 --workers 8
```

---

## 阶段 6：V2 世界书、V1.1「轻灵魂」角色卡、声纹池与 PNG 打包

### 6.1 SillyTavern V2 世界书
融合单元总纲、239 位 Tier-1 人物传记与中英双语触发词（`key` / `keysecondary`）：

```bash
python3 "$REPO_DIR/data-pipeline/scripts/build_worldbook.py" --execute
python3 "$REPO_DIR/data-pipeline/scripts/build_worldbook.py" --verify

python3 "$REPO_DIR/data-pipeline/scripts/upgrade_worldbook_gfl1.py" --execute
python3 "$REPO_DIR/data-pipeline/scripts/upgrade_worldbook_gfl1.py" --verify
```

产出 `output/worldbook/worldbook_gfl1.json` 与 `trigger_keys_bilingual.json`。

### 6.2 V1.1「轻灵魂」角色卡 + 声纹池 + PNG 打包
避免将数万字生平塞进上下文，采用 **“轻灵魂卡面 + 重知识库按需召回”** 策略：
1. **轻灵魂角色卡（约 2,000–3,500 字）**：仅保留高密度性格内核、情绪触发点、人际动态、说话节奏与防 OOC 红线，详细过往交给知识库按需召回。
2. **原著声纹池（`quotes/<角色名>.txt`）**：从 `speeches.jsonl` 按章节与情绪抽样约 **160 段真实原话**，作为对话时的语感锚点，杜绝脸谱化口癖。
3. **PNG 角色卡打包**（可选，需 `Pillow`）：将立绘放入 `output/_portraits_raw/` 后，将 V2 JSON 写入 PNG `chara` tEXt 块并做往返校验：

```bash
python3 "$REPO_DIR/data-pipeline/scripts/pack_chara_cards.py"
```

---

## 阶段 7：4 GB VRAM 本地混合检索 + Cross-Encoder 重排知识库

**核心组件**：`data-pipeline/scripts/build_kb_chunks.py` 与 `data-pipeline/kb_service/`（`db.py`、`embedder.py`、`reranker.py`、`ingest.py`、`mcp_server.py`、`api_server.py`、`test_kb.py`）。

### 7.1 三视图切片与防剧透时间锁
每个作品导出三类独立 JSONL 视图，均携带 `timeline_order` 字段；检索时传入 `max_timeline_order` 即可封锁后续剧透：
* `story_chunks.jsonl`：场景原文切片
* `character_memory_chunks.jsonl`：按角色隔离的经历切片
* `character_style_chunks.jsonl`：按角色隔离的原著声纹切片

### 7.2 独立 CUDA 虚拟环境与建库命令

```bash
# 1) 在大容量目录创建隔离虚拟环境与缓存
export RP_ROOT="$HOME/griffin_workspace/rp"
export HF_HOME="$RP_ROOT/.cache/huggingface"
export PIP_CACHE_DIR="$RP_ROOT/.cache/pip"
export TMPDIR="$RP_ROOT/.cache/tmp"
mkdir -p "$HF_HOME" "$PIP_CACHE_DIR" "$TMPDIR"

python3 -m venv "$RP_ROOT/.venv_kb"
"$RP_ROOT/.venv_kb/bin/pip" install torch --index-url https://download.pytorch.org/whl/cu124
"$RP_ROOT/.venv_kb/bin/pip" install -r "$REPO_DIR/data-pipeline/kb_service/requirements.txt"

# 2) 生成三视图 JSONL 切片
python3 "$REPO_DIR/data-pipeline/scripts/build_kb_chunks.py" --game all

# 3) 构建 GFL1 混合库（SQLite FTS5 + sqlite-vec 768 维 FP16 向量；约 68k chunks，DB ~473 MiB）
rm -f data/kb_export/gfl1_kb.db
EMBED_PROVIDER=local EMBED_MODEL=BAAI/bge-base-zh-v1.5 EMBED_FP16=1 EMBED_BATCH_SIZE=64 \
  "$RP_ROOT/.venv_kb/bin/python" "$REPO_DIR/data-pipeline/kb_service/ingest.py" \
  --game gfl1 --input-dir data/kb_export/gfl1 --db-path data/kb_export/gfl1_kb.db

# 4) 构建 GFL2 轻量库（FTS5 + 查询时可选重排，DB ~250 MiB）
rm -f data/kb_export/gfl2_kb.db
python3 "$REPO_DIR/data-pipeline/kb_service/ingest.py" \
  --game gfl2 --input-dir data/kb_export/gfl2 --db-path data/kb_export/gfl2_kb.db --fts-only

# 5) 自动化全链路验收（含全部 MCP 工具）
"$RP_ROOT/.venv_kb/bin/python" "$REPO_DIR/data-pipeline/kb_service/test_kb.py"
```

### 7.3 两阶段召回与 MCP 管道规范
* **Stage 1（粗召回）**：SQLite FTS5 BM25 + `sqlite-vec` 向量余弦相似度，经 **RRF（Reciprocal Rank Fusion）** 融合取 Top-K 候选池。
* **Stage 2（精重排）**：`BAAI/bge-reranker-v2-m3`（FP16）Cross-Encoder 精排，双模型常驻显存仅约 `1,651 MiB`，适配 4 GB 显存笔记本。
* **显存热开关与管道洁净**：`mcp_server.py` 握手阶段（`initialize` / `tools/list`）**零模型加载**（< 50 ms）；所有进度条与模型日志强制输出至 `stderr`（通过 `HF_HUB_DISABLE_PROGRESS_BARS=1`、`TQDM_DISABLE=1`），严禁污染 JSON-RPC `stdout`；关闭 `gpu_kb_mode` 时调用 `gc.collect()` + `torch.cuda.empty_cache()` 即时释放显存。

---

## 阶段 8：挂载到 Griffin Agent Suite（8 插件模块化部署）

将上述产物整理至 `$RP_ROOT/assets/`：

```text
~/griffin_workspace/rp/assets/
├── characters/            # V1.1 轻灵魂角色卡 JSON（或 PNG）
├── quotes/                # 原著声纹池 <角色名>.txt
├── worldbook/             # worldbook_gfl1.json
└── knowledge_base/
    ├── kb_service/        # 复制自 data-pipeline/kb_service/
    ├── gfl1_kb.db         # 阶段 7 构建的 GFL1 混合库
    └── gfl2_kb.db         # 阶段 7 构建的 GFL2 轻量库
```

随后运行仓库根目录的 `install.py` 即可将 8 大插件完整接入 Antigravity（或参阅 [`docs/MIGRATION.md`](./MIGRATION.md) 接入其他宿主）：

```bash
python3 "$REPO_DIR/install.py" --non-interactive \
  --agy-config-dir "$HOME/.gemini/config" \
  --griffin-root "$HOME/griffin_workspace/griffin" \
  --rp-root "$HOME/griffin_workspace/rp" \
  --kb-python-bin "$HOME/griffin_workspace/rp/.venv_kb/bin/python" \
  --modules all
```

---

## 常见避坑清单

1. **每阶段结束后校验原语料 SHA-256**：运行 `clean_corpus.py --verify` 确认原始 TXT 零改动。
2. **禁止向 MCP `stdout` 打印任何调试日志**：所有非 JSON-RPC 输出必须走 `stderr`，否则宿主会判定 MCP 管道损坏。
3. **防复读与防脸谱化**：单靠角色卡 Prompt 容易连续复用相同口癖，务必配合 `mem/<conversation_id>.json` 中的 `recent_openings`、`recent_tropes_used` 与 `next_turn_avoid`。
4. **4 GB 显存 OOM 排查**：建库时如显存吃紧，可将 `EMBED_BATCH_SIZE` 从 `64` 调低至 `32` 或 `16`；日常纯编码时将 `gpu_kb_mode` 保持为 `false` 即可零显存运行。

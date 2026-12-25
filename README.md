# Griffin Agent Suite（格里芬 AI Agent 套件）

> 面向 AI 编程助手的模块化《少女前线》角色陪伴、持久化家园模拟与低显存剧情 RAG 框架。

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B%20stdlib%20core-3776AB.svg)](https://www.python.org/)
[![VRAM: 4GB Optional](https://img.shields.io/badge/RAG%20VRAM-4GB%20Optional%20(FP16)-76B900.svg)](./docs/DATA_PIPELINE.md)
[![MCP: Standard stdio](https://img.shields.io/badge/MCP-Standard%20stdio-orange.svg)](./docs/MIGRATION.md)

---

## 三层解耦架构

核心逻辑与数据引擎完全不依赖特定 AI 宿主；所有持久化状态与工具通过标准 **stdio MCP (Model Context Protocol)** 暴露，可按需挂载到 Antigravity、`dsh`（DeepSeek Harness）、OpenCode、Cursor 或 Cline。

```mermaid
flowchart TB
    subgraph L1["接入层 · 宿主适配（Antigravity / dsh / OpenCode / Cursor / Cline）"]
        A1["规则与提示词<br/>rules/AGENTS.md · .cursorrules"]
        A2["子代理编排<br/>Responder / Gchat / Fact / Operator / Clerk"]
        A3["MCP 客户端配置<br/>mcp_config.json / cordis.patch.yml"]
    end

    subgraph L2["协议层 · 8 大模块化插件（7 个独立 stdio MCP Server + 1 个语音调度核）"]
        M1["gfl-voice<br/>双模式调度"]
        M2["gfl-griffin-home<br/>家园/门禁/.objct"]
        M3["gfl-gchat / gfl-fact<br/>多人群聊 / 自由活动"]
        M4["gfl-griffin-economy<br/>Ed25519 UTXO 经济"]
        M5["gfl-griffin-facilities<br/>设施 .bud / 三层算力"]
        M6["gfl-griffin-integrity<br/>唯一化 / 违建隔离"]
        M7["gfl-kb<br/>4GB VRAM 混合 RAG"]
    end

    subgraph L3["核心层 · 纯 Python 3.10+ 零外部依赖引擎（gfl_core/）"]
        C1["griffin_home.py / state_store.py / mcp_stdio.py"]
        C2["gchat_manager.py / fact_manager.py / low_tier_llm.py"]
        C3["griffin_economy.py / ed25519_pure.py / griffin_facilities.py"]
        C4["griffin_registry.py / griffin_genesis_seal.py / griffin_watchdog.py"]
    end

    L1 <-->|JSON-RPC over stdio| L2
    L2 --> L3
```

---

## 它能做什么？

### 1. 工作模式双向上下文隔离：冷静写代码，轻量角色“配音”播报
* **主执行模型零污染**：工作模式（`chat_mode: false`）下，主代理不读取角色卡、传记或 RP 记忆，保持 100% 冷静客观地写代码、查日志、跑测试。
* **独立子代理播报**：任务完成后，主代理只把精炼的结构化事实草稿（结论、代码块、文件路径、命令）交给轻量子代理 `gfl-persona-responder`，由后者读取角色卡与会话防复读记忆，用自然角色口吻重写并 **100% 原样保留代码块、路径与技术事实**。
* **Chat 模式反向隔离**：在 Chat 模式（`chat_mode: true`）聊天时若突然需要改代码或排障，主代理自动派发带 `[CHAT_MODE_TASK_WORKER]` 标记的纯技术子代理在隔离上下文中完成工程任务，杜绝人设干扰代码质量。

### 2. Chat 模式与格里芬持久化家园
* **真实目录映射与三级门禁**：每位人形拥有独立的 `<角色名>的家/`（含 `house_rules.md` 家规、`lounge/` 客厅、`locker/` 收藏柜、`private/` 私人区、`memory/` 记忆、`relations/` 关系图谱）与公共区 `格里芬公共区/`。
  * **L1 客厅**：开放串门与留言，所有跨家访问强制追加 `visitor_log.jsonl` 留痕；
  * **L2 收藏柜**：按同小队或信任度阈值放行；
  * **L3 私人区**：仅主人可见，支持特定角色的安全试探告警与审计特规。
* **物理化 `.objct` 物品与容器**：礼物、道具统一以轻量 JSON `.objct` 存储，容器为文件夹（如 `locker/战术装备箱/`、`lounge/礼物篮/`），支持赠送、移动与跨家传递。
* **5 GB 双端容量预警**：写入前实时统计家园总占用，80% 预警、95% 自动归档旧日志、100% 硬拦截 `QUOTA_EXCEEDED`。

### 3. 多人群聊剧场（Gchat）与自主自由活动（Fact）
* **Gchat 多人群聊**：指定地点与多位参与人形，主代理退居场控/书记员，开启 N 个独立纯读 `gfl-gchat-actor` 子代理（1 人形 = 1 独立上下文），由中心引擎带文件锁顺序原子写入 `Gchat[YYYYMMDD-NN].md`，散场自动沉淀会话记忆并更新两两 `relations.json`。
* **Fact 自主自由活动（每轮暂停决策制）**：支持多位人形在格里芬内自主串门、闲逛、消费、送礼、写私人日记（L3 内容绝不泄露到公共实录），**每完成 1 轮强制暂停**并汇报剧场实录与状态变化，等待用户决定继续、插手或归档封存。

### 4. 可选硬核扩展：密码学经济、设施体系、防违建监控与 4GB 显存 RAG
* **Ed25519 双签 UTXO 采购币（`.mny`）**：纯 Python 实现 Ed25519 签名 + 哈希链防双花账本，支持钱包查询、转账、验钞、国库拨款与后勤商店购物。
* **`.bud` 设施资产与三层算力分层**：
  * **基础设施**（双向交易所、自动化后勤工厂）：由 Tier 0 确定性 Python 执行汇率与配方，禁止主观干预，严格国库校验不自动增发；
  * **个性化设施**（如 `M16的酒商店.bud`）：由运营人形子代理 `gfl-facility-operator` 自主定价、打折与接待；
  * **三层算力分层（Tier 0/1/2）**：确定性引擎零 Token → 机械文书交低级模型层（`gfl-clerk-worker`） → 心智与情感互动独占主力模型。
* **全资产唯一化与按需违建监控**：合法目录持 `.deed` 地契、归档记录设为 `immutable: true`，按需单实例巡检自动隔离未注册克隆或篡改文件至 7 天隔离区。
* **4GB VRAM 可选混合 RAG（`gfl-kb`）**：SQLite FTS5 BM25 + `sqlite-vec` FP16 向量 + `bge-reranker-v2-m3` Cross-Encoder 重排，支持显存热开关，显存占用仅 ~1.65 GiB；关闭时零显存运行。

---

## 插件体系：一级核心 + 二级可选插件菜单

套件采用 **“一级核心必装 + 二级可选插件动态发现”** 的零硬编码目录架构：
* **`plugins/core/`（一级核心底座）**：`gfl-voice` — 零显存、零 MCP 的双模式调度与角色播报核心；
* **`plugins/optional/`（二级可选扩展）**：所有可选能力插件均存放于此，安装器 `install.py` 会**自动扫描 `plugins/optional/*/plugin.json`** 并动态生成二级交互菜单（安装到 `~/.gemini/config/plugins/<plugin_name>` 时自动平铺为 Antigravity 标准目录）。

### 一级核心插件（`plugins/core/`）

| 模块简称 | 插件目录名 | 核心功能 | 外部依赖 / 显存需求 |
|---|---|---|---|
| `voice` | `gfl-voice` | 全局角色播报、工作/Chat 分会话切换、上下文双向隔离、配置 Skill | 无（纯 Python 标准库） |

### 二级可选插件菜单（`plugins/optional/` · 自动发现）

<details open>
<summary>展开 / 折叠当前内置的 7 个二级可选插件清单</summary>

| 模块简称 | 插件目录名 | 核心功能 | 默认勾选 | 外部依赖 / 显存需求 |
|---|---|---|---|---|
| `home` | `gfl-griffin-home` | 格里芬持久化家园、L1–L3 门禁、`.objct` 物品与容器、信箱与 5GB 配额 | **是** | 无（纯 Python 标准库） |
| `economy` | `gfl-griffin-economy` | Ed25519 双签 UTXO 采购币（`.mny`）、钱包、转账、防伪验钞与商店 | 否 | 无（内置 `ed25519_pure.py`） |
| `facilities` | `gfl-griffin-facilities` | `.bud` 基础设施与个性化设施运营、三层算力分层与文书子代理 | 否 | 无（可选配置低级 LLM CLI/API） |
| `integrity` | `gfl-griffin-integrity` | `.deed` 地契、全资产唯一化双签、按需违建巡检与 7 天隔离区 | 否 | 无（纯 Python 标准库） |
| `gchat` | `gfl-gchat` | 多人群聊剧场（场控轮次制 + 中心原子落盘 + 散场关系沉淀） | 否 | 无（纯 Python 标准库） |
| `fact` | `gfl-fact` | 多角色自主自由活动（每轮暂停决策制 + L3 隐私隔离 + 归档封存） | 否 | 无（纯 Python 标准库） |
| `kb` | `gfl-kb` | 本地混合检索（FTS5 + `sqlite-vec` + Cross-Encoder）与显存热开关 | 否 | `torch`、`sentence-transformers`、`sqlite-vec`、`numpy`（可选 4GB VRAM） |

</details>

<details>
<summary>如何新增一个可选插件？（3 步零改代码接入二级菜单）</summary>

得益于 `install.py` 的动态目录扫描机制，以后新增任何可选插件**无需修改 `install.py` 的任何硬编码列表**：
1. **新建目录**：在 `plugins/optional/<你的插件名>/` 下创建插件目录（如 `plugins/optional/gfl-my-addon/`），按需放入 `rules/AGENTS.md`、`agents/`、`scripts/` 与 `mcp_config.json.tmpl`。
2. **编写清单**：在目录内添加 `plugin.json`，填写 `name`、`displayName`、`version`、`description` 与 `disabled`（默认建议 `true`）。
3. **自动上线**：直接运行 `python3 install.py` 进入「`[2] 进入可选插件二级菜单`」或执行 `python3 install.py --list-plugins`，新插件会自动出现在二级菜单与 `--modules` 参数中（自动支持完整目录名及去掉 `gfl-` / `gfl-griffin-` 前缀后的简称）。

</details>

---

## 5 分钟快速上手（Antigravity）

### 1. 克隆仓库

```bash
git clone https://github.com/your-org/griffin-agent-suite.git
cd griffin-agent-suite
```

### 2. 运行一键安装器（交互式或无交互模式）

安装器纯 Python 3 标准库实现，会自动复制 `gfl_core`、渲染所有 `mcp_config.json.tmpl` 路径占位符、初始化 `state.json`（已存在时自动保留不覆盖），并在资产目录为空时自动注入内置占位示例角色 **`DEMO-01`**（来自 `examples/example_doll.json` 与 `examples/example_quotes.txt`），让你零版权顾虑即可立刻体验完整流程。

```bash
# 方式 A：交互式一级 / 二级菜单（支持勾选任意可选插件、全选/反选或卸载）
python3 install.py

# 查看当前自动发现的核心插件与二级可选插件清单
python3 install.py --list-plugins

# 方式 B：非交互式一键安装核心 + 家园模块（零外部依赖）
python3 install.py --non-interactive \
  --agy-config-dir "$HOME/.gemini/config" \
  --griffin-root "$HOME/griffin_workspace/griffin" \
  --rp-root "$HOME/griffin_workspace/rp" \
  --modules voice,home

# 方式 C：安装全部模块（核心 + 所有自动发现的可选插件；如已构建本地 KB，可指定 --kb-python-bin）
python3 install.py --non-interactive \
  --modules all \
  --kb-python-bin "$HOME/griffin_workspace/rp/.venv_kb/bin/python"
```

<details>
<summary>查看 <code>install.py</code> 全部 CLI 参数与卸载命令</summary>

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--non-interactive` | `false` | 跳过交互菜单，直接使用 CLI 参数与默认值 |
| `--list-plugins` | `false` | 列出 `plugins/core/*` 与 `plugins/optional/*` 动态发现的全部插件并退出 |
| `--agy-config-dir` | `~/.gemini/config` | Antigravity 配置根目录 |
| `--griffin-root` | `~/griffin_workspace/griffin` | 格里芬家园持久化根目录 |
| `--rp-root` | `~/griffin_workspace/rp` | 角色卡资产（`assets/`）与会话记忆（`mem/`）根目录 |
| `--python-bin` | 当前 `sys.executable` | 运行标准库 MCP Server 的 Python 解释器 |
| `--kb-python-bin` | 同 `--python-bin` | 运行 `gfl-kb` 所需的虚拟环境 Python（含 CUDA/向量依赖） |
| `--modules` | `voice,home` | 逗号分隔的插件简称或完整插件名（动态匹配），或 `core` / `all` |
| `--uninstall` | `false` | 卸载所选插件与 `gfl_core`（自动保留用户 `state.json` 与 `.griffin_keys`） |

卸载示例：

```bash
python3 install.py --non-interactive --uninstall --modules all
```

</details>

### 3. 启动验证与添加自定义角色

1. 重启或刷新 Antigravity 插件配置，即可在工具列表中看到已安装的 `gfl-*` MCP 服务。
2. 开箱默认角色为 `DEMO-01`（演习人形一号，占位模板位于 `examples/example_doll.json`）。你可以直接仿照该 SillyTavern V2 JSON 结构，把自己的角色卡放到 `~/griffin_workspace/rp/assets/characters/<角色名>.json`，并将原著台词声纹池放到 `~/griffin_workspace/rp/assets/quotes/<角色名>.txt`。
3. 运行核心单元测试验证本机环境：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s gfl_core/tests -v
```

---

## 不用 Antigravity？跨宿主迁移导航

`gfl_core/` 与 7 个 MCP Server 均为标准 Python stdio 实现，不绑定 Antigravity。不同宿主的接入方式对比如下：

| 目标宿主 | 接入方案 | 规则注入方式 | 子代理 / 多角色处理 | 仓库参考 |
|---|---|---|---|---|
| **Antigravity** | 原生 `install.py` 一键安装 8 插件 | 自动加载各插件 `rules/AGENTS.md` | 原生 `invoke_subagent` 完整支持 5 类专用子代理 | `install.py` |
| **`dsh`（DeepSeek Harness）** | Cordis 插件骨架 `plugin-gfl-voice` + `cordis.patch.yml` | 注入 `adapters/dsh/payload/AGENTS.md`（内置反“鱼八股”铁律） | 原生 `subagent` / `send_message` 桥接 | `adapters/dsh/` |
| **OpenCode / Cursor / Cline** | 复制 `mcp_servers.example.json` 注册 7 个 stdio MCP | 合并所需插件的 `rules/AGENTS.md` 到 `AGENTS.md` / `.cursorrules` | 支持 Subagent 的宿主直接映射，单代理宿主平滑降级为单会话 Prompt | `adapters/generic-mcp/` |

完整步骤与配置示例请参阅 [**跨宿主迁移指南（`docs/MIGRATION.md`）**](./docs/MIGRATION.md)。

---

## 数据与知识库怎么来？（代码与数据分离）

为严格遵守知识产权与开源仓库体积规范，**本仓库仅提供纯代码框架、数据处理管线与原创占位示例（`DEMO-01`），不包含任何受版权保护的官方游戏剧本、角色立绘、角色卡数据或 700MB+ SQLite 向量库**。

如果你已合法获取游戏剧情文本语料（剧情与角色元数据可参考/来源于 [Elmo Library](https://elmolibrary.com/)），可使用仓库内置的 `data-pipeline/` 脚本，按以下 8 阶段全自动复现完整的世界书、声纹池与 4GB 显存本地知识库：

```mermaid
flowchart LR
    Raw["自备原始剧情文本"] --> S1["1. 清洗与 SHA-256 锁定<br/>clean_corpus.py"]
    S1 --> S2["2. GFL1/GFL2 分库 IR<br/>parse_corpus.py"]
    S2 --> S3["3. 六级规则链说话人推测<br/>resolve_speakers.py"]
    S3 --> S4["4. 角色别名合并<br/>merge_characters.py"]
    S4 --> S5["5. Map-Reduce 摘要与传记<br/>summarize + timelines"]
    S5 --> S6["6. V2 世界书 & 角色卡打包<br/>worldbook + pack_chara"]
    S4 --> S7["7. FTS5 + sqlite-vec 构建<br/>build_kb_chunks + ingest"]
    S6 --> S8["8. 挂载到 8 插件套件"]
    S7 --> S8
```

详细命令、参数与 4GB VRAM 调优指南请参阅 [**数据管线与本地 RAG 构建指南（`docs/DATA_PIPELINE.md`）**](./docs/DATA_PIPELINE.md)。

---

## 仓库目录树

```text
griffin-agent-suite/
├── install.py                  # 跨平台一键安装 / 卸载器（动态扫描 + 一级/二级交互菜单）
├── LICENSE                     # MIT + NO CLAUDE License (MITNC-1.0) + IP 版权声明
├── README.md                   # 项目总览（本文件）
├── docs/
│   ├── ARCHITECTURE.md         # 核心技术架构（上下文隔离/门禁/UTXO/算力分层）
│   ├── DATA_PIPELINE.md        # 8 阶段数据清洗、角色卡制作与 4GB 显存 RAG 指南
│   └── MIGRATION.md            # 迁移至 dsh / OpenCode / Cursor / Cline 指南
├── gfl_core/                   # 平台无关核心引擎（纯 Python 3.10+ 标准库）
│   ├── griffin_home.py         # 家园、L1-L3 门禁、.objct 物品与 5GB 配额
│   ├── griffin_economy.py      # Ed25519 UTXO 采购币经济与商店
│   ├── ed25519_pure.py         # 纯 Python Ed25519 密码学实现
│   ├── griffin_facilities.py   # .bud 设施资产与双向交易/工厂引擎
│   ├── griffin_registry.py     # 全资产注册表与非侵入哈希双签
│   ├── griffin_genesis_seal.py # 创世封存与存量资产签章
│   ├── griffin_watchdog.py     # 按需单实例违建巡检与隔离区
│   ├── gchat_manager.py        # Gchat 多人群聊场控与原子落盘引擎
│   ├── fact_manager.py         # Fact 自由活动态势与每轮提交引擎
│   ├── low_tier_llm.py         # Tier 1 低级模型适配器（CLI / OpenAI 兼容 / 模板降级）
│   ├── mcp_stdio.py            # 极简标准 stdio JSON-RPC MCP 服务基类
│   ├── state_store.py          # 全局/分会话 state.json 原子读写
│   ├── capability.py           # 模块能力探测与软降级
│   └── tests/                  # 单元测试套件（unittest）
├── plugins/                    # 二级目录插件体系（安装时自动平铺至 ~/.gemini/config/plugins/）
│   ├── core/                   # 一级核心必装插件
│   │   └── gfl-voice/
│   └── optional/               # 二级可选插件（放置新目录即可被安装器自动发现）
│       ├── gfl-griffin-home/
│       ├── gfl-griffin-economy/
│       ├── gfl-griffin-facilities/
│       ├── gfl-griffin-integrity/
│       ├── gfl-gchat/
│       ├── gfl-fact/
│       └── gfl-kb/
├── adapters/                   # 跨宿主适配器
│   ├── dsh/                    # DSH / Cordis 插件骨架、反“鱼八股”规则与安装器
│   └── generic-mcp/            # 通用 MCP 客户端配置模板（mcp_servers.example.json）
├── data-pipeline/              # 离线数据清洗、角色卡打包与本地 RAG 服务源码
│   ├── scripts/                # 阶段 1–6 及切片导出脚本
│   └── kb_service/             # SQLite FTS5 + sqlite-vec + Cross-Encoder MCP 服务
└── examples/                   # 原创无版权占位模板（DEMO-01）
    ├── example_doll.json
    └── example_quotes.txt
```

---

## 开源协议、版权声明与致谢

* **开源协议**：本项目代码与文档采用官方 [**MIT + NO CLAUDE License (`MITNC-1.0`)**](./LICENSE)（源自 [`the-shop/mitnc`](https://github.com/the-shop/mitnc)）：在保留标准 MIT 授权条款的同时，明确将 Anthropic, PBC 及其关联实体与 Claude 系列模型/官方客户端/爬虫训练管线列为 Excluded Party 并保留全部权利（含 EU Directive 2019/790 Art. 4(3) 文本与数据挖掘保留条款）。
* **IP 版权声明**：《少女前线》（Girls' Frontline）及其角色设定、剧情文本、美术立绘与相关商标之知识产权均归**上海散爆网络科技有限公司（Sunborn Network Technology Co., Ltd.）**所有。本项目为非官方、非商业性质的技术框架与数据处理工具链，不分发任何受版权保护的官方游戏剧本、美术资产或专有数据。
* **致谢**：剧情与角色元数据参考来源 [Elmo Library](https://elmolibrary.com/)。

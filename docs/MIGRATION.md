# 跨宿主迁移指南（`dsh` / OpenCode / Cursor / Cline）

Griffin Agent Suite 采用 **“核心引擎平台无关 + 接入层按宿主映射”** 的分层架构：
* **`gfl_core/`**（全部业务逻辑、文件系统状态机、Ed25519 账本、原子文件锁、MCP stdio 基类）是 100% 纯 Python 3.10+ 标准库代码，与 Antigravity 零耦合；
* **7 个独立 MCP Server**（`gfl-griffin-home`、`gfl-griffin-economy`、`gfl-griffin-facilities`、`gfl-griffin-integrity`、`gfl-gchat`、`gfl-fact`、`gfl-kb`）均遵循标准 **JSON-RPC over stdio** 协议；
* 只有**规则注入方式**、**MCP 配置文件路径**与**子代理调度原语**需要按目标 AI 宿主进行轻量映射。

---

## 一、核心组件跨宿主对照表

| 能力维度 | Antigravity（原生） | `dsh`（DeepSeek Harness / Cordis） | OpenCode / Cursor / Cline 等通用 MCP 宿主 |
|---|---|---|---|
| **核心运行时** | `~/.gemini/config/gfl_core/` | 同右（经 `install.py` 安装后复用） | 同右（经 `install.py` 安装后复用） |
| **MCP 工具暴露** | 各插件内 `mcp_config.json` | Cordis `cordis.patch.yml` 注册 stdio MCP | 宿主 MCP 配置文件（参考 `adapters/generic-mcp/mcp_servers.example.json`） |
| **行为规则与隔离红线** | 各插件 `rules/AGENTS.md` 自动加载 | `adapters/dsh/payload/AGENTS.md`（含反“鱼八股”铁律） | 合并所需插件的 `rules/AGENTS.md` 至 `AGENTS.md` / `.cursorrules` / `.clinerules` |
| **会话 ID（`conversation_id`）** | 宿主自动提供 | Cordis 插件 `plugin-gfl-voice` 自动注入 `{{sessionId}}`（缺省回落 `"default"`） | 使用宿主会话 ID，或在规则中约定固定/日期标识（如 `"default"`） |
| **工作模式播报子代理** | `gfl-persona-responder` | `dsh` 原生 `subagent` + `send_message` | 支持 Subagent 的宿主（如 OpenCode）可映射为子代理；无 Subagent 宿主平滑降级为单会话末尾润色 Prompt |
| **多角色 Gchat / Fact** | 1 人形 = 1 独立 `gfl-gchat-actor` / `gfl-fact-actor` | 同左（经 `dsh` 原生 `subagent` 调度） | 有 Subagent 时同左；无 Subagent 时由主代理按角色卡分轮次依次调用 `griffin_gchat_append` / `griffin_fact_commit` |

---

## 二、先决步骤：准备统一的 `gfl_core` 与配置底座

无论迁移到哪个宿主，建议先用根目录的 `install.py` 将 `gfl_core`、渲染后的插件脚本与默认 `state.json` 部署到一个干净的配置根目录（例如 `~/.griffin-suite` 或 `~/.gemini/config`）：

```bash
python3 install.py --non-interactive \
  --agy-config-dir "$HOME/.griffin-suite" \
  --griffin-root "$HOME/griffin_workspace/griffin" \
  --rp-root "$HOME/griffin_workspace/rp" \
  --modules all
```

完成后，`$HOME/.griffin-suite` 下会生成：
* `gfl_core/`：全部核心 Python 模块；
* `plugins/gfl-voice/state.json`：已渲染真实路径的全局状态文件；
* `plugins/<module>/scripts/*_mcp_entry.py`：7 个可直接运行的 stdio MCP 入口脚本。

---

## 三、迁移到 `dsh`（DeepSeek Harness / Cordis）完整指南

仓库的 `adapters/dsh/` 目录提供了面向 **DSH / Cordis** 的完整适配骨架：
* `adapters/dsh/payload/plugin-gfl-voice/`：Cordis 插件入口（`index.mjs`、`package.json`），负责向上下文注入 `{{sessionId}}` 并桥接角色配置；
* `adapters/dsh/payload/AGENTS.md`：针对 DeepSeek 系列模型定制的规则模板；
* `adapters/dsh/payload/agents/` & `skills/`：适配 `dsh` 沙箱的子代理提示词与 `/gfl-voice-config` 技能；
* `adapters/dsh/installer/`：环境检测（`env_check.py`）、安装/卸载脚本（`install_dsh.py`）、可选 GPU 知识库依赖安装（`install_gpu_kb.py`）与校验脚本（`verify_install.py`）。

### 3.1 关键适配特性
1. **沙箱安全读写**：在 `dsh` 的 `workspace-write` 沙箱下，规则禁止主代理用 shell 跨目录硬改 `state.json` 或记忆文件，统一改走 MCP 工具进行受控读写。
2. **DeepSeek 反“鱼八股”协议（Anti-Fish-Slop Protocol）**：`adapters/dsh/payload/AGENTS.md` 第三章内置了针对 DeepSeek 中文角色扮演习惯的强约束：
   * 禁用排比递进套话（「不是……而是……」「与其说……不如说……」）、网文微表情陈词（「眼底闪过一丝……」「空气仿佛凝固了」）与结尾强行哲理升华；
   * 动作描写硬上限：每轮最多 0–2 处、单处 ≤ 20 字；严肃排障时降为 0 处；
   * 强制结合 `recent_openings`、`recent_tropes_used` 与 `next_turn_avoid` 实现防复读闭环。

### 3.2 接入新版 7 个独立 stdio MCP Server

1. 先运行环境检测与 Cordis 插件部署参考脚本：
   ```bash
   python3 adapters/dsh/installer/env_check.py
   # 按本机 DSH_HOME（默认 ~/.dsh）与 target-scope（global 或 profile:<name>）部署 Cordis 骨架
   python3 adapters/dsh/installer/install_dsh.py --help
   ```
2. 在 `$DSH_HOME/cordis.patch.yml`（或 `profiles/<name>/cordis.patch.yml`）的 `mcpServers` 节点下，挂载第二章生成的 7 个独立 stdio MCP 入口（可按需只挂载 `gfl-griffin-home` 等子集）：

```yaml
mcpServers:
  gfl-griffin-home:
    command: python3
    args:
      - "~/.griffin-suite/plugins/gfl-griffin-home/scripts/home_mcp_entry.py"
    env:
      GFL_VOICE_STATE: "~/.griffin-suite/plugins/gfl-voice/state.json"
      GFL_CONFIG_DIR: "~/.griffin-suite"
      GFL_CORE_DIR: "~/.griffin-suite/gfl_core"
      GFL_GRIFFIN_ROOT: "~/griffin_workspace/griffin"
  gfl-griffin-economy:
    command: python3
    args:
      - "~/.griffin-suite/plugins/gfl-griffin-economy/scripts/economy_mcp_entry.py"
    env:
      GFL_VOICE_STATE: "~/.griffin-suite/plugins/gfl-voice/state.json"
      GFL_CONFIG_DIR: "~/.griffin-suite"
      GFL_CORE_DIR: "~/.griffin-suite/gfl_core"
      GFL_GRIFFIN_ROOT: "~/griffin_workspace/griffin"
  # 同理按需追加 gfl-griffin-facilities / gfl-griffin-integrity / gfl-gchat / gfl-fact / gfl-kb
```

> **提示**：YAML 中如目标宿主不自动展开 `~`，请将 `~` 替换为你的绝对路径（如 `/Users/<you>` 或 `$HOME` 展开后的路径）。

3. 将 `adapters/dsh/payload/AGENTS.md` 中的规则块合并到 `dsh` 全局指令文件中，并把需要启用的新模块规则（如 `plugins/optional/gfl-griffin-economy/rules/AGENTS.md`、`plugins/optional/gfl-fact/rules/AGENTS.md`）按需附在末尾。

---

## 四、迁移到 OpenCode / Cursor / Cline 等通用 MCP 宿主

### 4.1 注册标准 stdio MCP Servers

仓库已提供开箱即用的模板：[`adapters/generic-mcp/mcp_servers.example.json`](../adapters/generic-mcp/mcp_servers.example.json)。

将模板中的以下 5 个占位符替换为你的本机真实路径（不要留未展开的 `{{...}}`）：
* `{{PYTHON_BIN}}`：Python 3.10+ 可执行文件路径（如 `/usr/bin/python3`）
* `{{KB_PYTHON_BIN}}`：仅 `gfl-kb` 需要，指向装有 PyTorch/`sqlite-vec` 的虚拟环境 Python
* `{{AGY_CONFIG_DIR}}`：第二章安装 `gfl_core` 与插件脚本的目录（如 `$HOME/.griffin-suite`）
* `{{GRIFFIN_ROOT}}`：格里芬家园数据目录（如 `$HOME/griffin_workspace/griffin`）
* `{{RP_ROOT}}`：角色卡与记忆目录（如 `$HOME/griffin_workspace/rp`）

随后按目标宿主位置写入配置：
* **OpenCode**：写入 OpenCode 的 MCP 配置文件（`opencode.json` 中 `mcp` 节点，按其 schema 对应 `command` 与 `environment`）；
* **Cursor**：写入 `~/.cursor/mcp.json` 或项目 `.cursor/mcp.json`；
* **Cline**：写入 Cline 扩展设置中的 `cline_mcp_settings.json` 的 `mcpServers` 字段。

> **协议提示**：根据项目 [`LICENSE`](../LICENSE)（官方 [`MITNC-1.0`](https://github.com/the-shop/mitnc) / MIT + NO CLAUDE License），本套件不授权接入 Anthropic / Claude 系列模型或官方客户端。

最小化挂载示例（仅启用家园 + Gchat，零外部依赖）：

```json
{
  "mcpServers": {
    "gfl-griffin-home": {
      "command": "python3",
      "args": ["/path/to/.griffin-suite/plugins/gfl-griffin-home/scripts/home_mcp_entry.py"],
      "env": {
        "GFL_VOICE_STATE": "/path/to/.griffin-suite/plugins/gfl-voice/state.json",
        "GFL_CONFIG_DIR": "/path/to/.griffin-suite",
        "GFL_CORE_DIR": "/path/to/.griffin-suite/gfl_core",
        "GFL_GRIFFIN_ROOT": "/path/to/griffin_workspace/griffin"
      }
    },
    "gfl-gchat": {
      "command": "python3",
      "args": ["/path/to/.griffin-suite/plugins/gfl-gchat/scripts/gchat_mcp_entry.py"],
      "env": {
        "GFL_VOICE_STATE": "/path/to/.griffin-suite/plugins/gfl-voice/state.json",
        "GFL_CONFIG_DIR": "/path/to/.griffin-suite",
        "GFL_CORE_DIR": "/path/to/.griffin-suite/gfl_core",
        "GFL_GRIFFIN_ROOT": "/path/to/griffin_workspace/griffin"
      }
    }
  }
}
```

### 4.2 合并规则文件（`AGENTS.md` / `.cursorrules` / `.clinerules`）

按你实际启用的模块，将对应插件的规则片段拼接进宿主的全局或项目指令文件（源码仓库按 `core/` 与 `optional/` 分层，安装后位于 `<config_dir>/plugins/<plugin_name>/rules/AGENTS.md`）：
1. 必选：`plugins/core/gfl-voice/rules/AGENTS.md`（双模式调度与上下文隔离）
2. 按需追加（均位于 `plugins/optional/` 下）：
   * 家园：`plugins/optional/gfl-griffin-home/rules/AGENTS.md`
   * 经济：`plugins/optional/gfl-griffin-economy/rules/AGENTS.md`
   * 设施与算力分层：`plugins/optional/gfl-griffin-facilities/rules/AGENTS.md`
   * 唯一化监控：`plugins/optional/gfl-griffin-integrity/rules/AGENTS.md`
   * Gchat / Fact：`plugins/optional/gfl-gchat/rules/AGENTS.md`、`plugins/optional/gfl-fact/rules/AGENTS.md`
   * 知识库：`plugins/optional/gfl-kb/rules/AGENTS.md`

### 4.3 无子代理宿主的平滑降级策略

并非所有 AI 编程宿主都具备多子代理并发编排能力，你可以按以下方式平滑退化，保留 90% 以上体验：

| 功能场景 | 支持 Subagent 的宿主（如 OpenCode） | 仅支持单会话的宿主（如基础 IDE Chat） |
|---|---|---|
| **工作模式播报** | 将 `plugins/core/gfl-voice/agents/gfl-persona-responder.md` 注册为自定义 Subagent（如 `.opencode/agents/`），主代理仅传事实草稿 | 在 `AGENTS.md` / `.cursorrules` 中约定：先完成冷静客观的工程分析与代码修改，仅在最终回复的自然语言总结段落套用目标角色口吻，代码块与命令原样输出 |
| **Chat 模式工程任务** | 派发带 `[CHAT_MODE_TASK_WORKER]` 首行标记的 Subagent 客观执行 | 在规则中明确：进入工具调用与代码编辑阶段时暂停角色描写，输出最终结果后再切回角色口吻 |
| **Gchat / Fact 多人剧场** | 每位角色派发 1 个独立 Subagent，依次读最新记录并提交 | 由单主代理按顺序读取各位角色卡，在单轮内依次扮演各角色，并通过 `griffin_gchat_append` / `griffin_fact_commit` 逐条原子落盘 |

---

## 五、迁移后自检清单

1. **MCP 握手测试**：任选一个入口脚本，发送标准 JSON-RPC `initialize` 请求确认 50 ms 内返回且 `stdout` 无杂音：
   ```bash
   printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n' | \
     GFL_VOICE_STATE="$HOME/.griffin-suite/plugins/gfl-voice/state.json" \
     GFL_CONFIG_DIR="$HOME/.griffin-suite" \
     GFL_CORE_DIR="$HOME/.griffin-suite/gfl_core" \
     GFL_GRIFFIN_ROOT="$HOME/griffin_workspace/griffin" \
     python3 "$HOME/.griffin-suite/plugins/gfl-griffin-home/scripts/home_mcp_entry.py"
   ```
2. **确认 `state.json` 合法且无占位符**：确保无残留 `{{GRIFFIN_ROOT}}` 或 `{{RP_ROOT}}`。
3. **验证 Chat 模式隔离**：在 `chat_mode: false` 时调用 `griffin_read_home`，应被 `gfl_core` 拒绝并提示当前处于工作模式单向隔离状态。

# DSH / Cordis 宿主适配器（`adapters/dsh`）

本目录收录了面向 **DSH / Cordis**（`plugin-gfl-voice`）的轻量化插件骨架与跨平台安装器参考脚本，不包含任何官方剧情资产、SQLite 数据库或本机密钥。

## 目录结构

- `payload/plugin-gfl-voice/`：Cordis 插件入口（`index.mjs`、`package.json`），提供角色播报、Chat 模式与 MCP 工具桥接。
- `payload/agents/` & `payload/skills/` & `payload/AGENTS.md`：适配 DSH 宿主的子代理提示词、技能配置与规则模板。
- `installer/`：环境检测（`env_check.py`）、DSH 插件部署（`install_dsh.py`）、可选 GPU 知识库依赖安装（`install_gpu_kb.py`）与安装校验（`verify_install.py`）。

## 使用说明

1. 请先使用仓库根目录的 `install.py` 安装核心 `gfl_core` 与所需 MCP 插件，并准备好角色卡资产目录（可参考 `examples/` 或通过 `data-pipeline/` 自建）。
2. 根据本机 DSH/Cordis 插件目录结构，参考 `installer/install_dsh.py` 将 `payload/plugin-gfl-voice` 挂载到 Cordis 插件加载路径中，并在配置中指向已渲染的 `state.json` 与 `gfl_core`。

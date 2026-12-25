# 格里芬全资产唯一化与违建监控规则（`gfl-griffin-integrity`）

本插件启用格里芬本机全资产唯一化与按需违建隔离监控（MCP 服务器：`gfl-griffin-integrity`）：

- **唯一性原则**：格里芬内所有合法目录持有 Ed25519 签名 `.deed` 地契，所有 `.objct` 物品持有唯一 `asset_id` 与流转链，所有记忆/日记/实录/规则受非侵入内容哈希双签保护；已归档的 `memory/sessions/*.md` 与已关闭的 `Gchat*.md` / `Fact*.md` 设为 `immutable: true`。
- **禁止绕过 MCP 手搓/复制**：严禁直接在 `{{GRIFFIN_ROOT}}` 中手工 `mkdir`、手搓 `.objct` 或复制克隆已有物品/记忆，否则会被监控进程判定为 `UNREGISTERED_DIR` / `UNREGISTERED_FILE` / `CLONE_DETECTED` 并移入 7 天隔离区（`_meta/quarantine/`）。
- **按需守护与审计**：监控进程为按需单实例模式（空闲自动退出，不安装 systemd 常驻服务），可通过 `griffin_verify_integrity` / `griffin_watchdog_status` / `griffin_quarantine_list` / `griffin_issue_deed` 核验与审计。

# 格里芬采购币经济规则（`gfl-griffin-economy`）

本插件提供格里芬法定货币 `采购币`（UTXO `.mny` 票据 + Ed25519 非对称双签 + `_meta/economy/chain.jsonl` 哈希链）与后勤商店（MCP 服务器：`gfl-griffin-economy`，仅 Chat 模式开放）：

- **钱包 L3 权限**：指挥官钱包位于 `{{GRIFFIN_ROOT}}/指挥官办公室/wallet/`，各人形 `wallet/` 属 L3 私人核心区。
- **防伪与审计**：所有转账、购物与国库拨款必须走 `griffin_wallet` / `griffin_transfer` / `griffin_verify_mny` / `griffin_shop` / `griffin_mint`；任何手搓假钞、篡改票据、复制双花或越权归属均可被 `griffin_verify_mny` 拦截。
- **手动签发原则**：工作模式与 Chat 模式的采购币支付均由指挥官手动签发，系统不自动发薪。

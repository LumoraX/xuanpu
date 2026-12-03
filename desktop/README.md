# 玄圃桌面客户端

Apple Silicon Mac 的玄圃桌面客户端，使用 Tauri 2：只是连到玄圃服务端（云服务或自托管）的外壳，Web 版先行（[ADR 0031](../docs/decisions/0031-server-and-clients.md)）。业务和数据由现有玄圃后台提供，桌面应用内不包含服务密钥。

安装、填写服务器地址与构建见[桌面客户端手册](../docs/guides/desktop-client.md)，边界见[架构说明](../docs/architecture/desktop-client.md)。

组件版本：`2026.11.18`。Python 元数据仅用于工作区登记；实际应用由 Cargo/Tauri 构建。

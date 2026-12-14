# 复旦 eLearning DSH 插件

独立安装包为 `@starpickerr/dsh-fudan-elearning`，适配官方 DSH Desktop 0.2.2-rc.5、0.3.0-rc.1 和 0.3.0-rc.2，支持 Windows x64 和 Apple 芯片的 Mac。在 DSH 的插件设置保存学工号和密码、检查连接。在对话里查询课程、公告、成绩和作业，并通过宿主权限管理下载与文件型作业提交。

凭据仅由 DSH 凭据服务管理，连接设置只供本机账号使用。模型工具通过 DSH 工具权限启用或限制。启用 Alcor 时可在简报中使用同一已配置来源，现有配置和已选范围沿用原来的连接身份。

公共包上线后，在 DSH「添加插件」输入 `@starpickerr/dsh-fudan-elearning`。包管理器会按系统选择组件，不需手动下载对应归档。已安装旧包 `@alcor/elearning` 时，在同一 Profile 先停用旧包再添加新包；不要同时启用两者。新包沿用原业务目录和凭据键，不是旧包详情中的直接更新。

独立 MCP 服务的用法见本仓根 README。构建插件时将 Alcor 产品仓克隆到相邻的 `dsh-alcor-secretary/` 目录，或将 `ALCOR_SOURCE` 指向 Alcor 检出目录。使用 Python 3.12 的 Conda 环境或本仓 `.venv`，从本仓根目录运行：

```text
python -m pip install --require-hashes -r requirements.lock
python -m pip install PyInstaller==6.22.3
cd plugin
npm ci
npm run pack:public
npm run pack:platform
```

仓库中的构建清单设为 private；只发布上述命令输出的归档，不从源码目录直接发布。维护者在 Apple Silicon 与 Windows x64 分别构建平台包，在 npm 公开发布两个精确版本的平台包后，再发布一份通用插件包。离线测试可用 `npm run pack:local -- /absolute/output` 生成带服务的单平台归档（不可发布）。

从 0.2.6 起，平台包把冻结服务和配套的 Chromium 一起放在 `server.tar.gz` 中，构建按 npm 的实际解包大小限制在 240 MiB 以内。首次启用时插件在当前 Profile 缓存中校验并展开这份归档，重启复用同一版本。无需安装脚本、联网下载浏览器或更改更新源；缓存与账号数据分开存放。

下载跨域课件时，正常使用系统 DNS；检测到 Fake-IP 或复旦文件域名的非公网解析时，仅将文件域名交给阿里公共 HTTPS DNS，不发送完整链接或凭据。回退连接使用校验过的公网 IP，保留系统 HTTP 代理和原域名 TLS 验证。查不到可用地址时停止下载，不修改系统 DNS 或 hosts。

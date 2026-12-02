# @starpickerr/dsh-fudan-elearning

MCP 来源：本工作区独立 dsh-fudan-elearning。源码摘要见平台组件内 `server.tar.gz` 的 `source.json`（单平台离线安装包中为 `server/source.json`）。

包含 Python、MCP Python SDK（MIT）、PyInstaller（GPL with bootloader exception）、Playwright（Apache-2.0） 及其运行依赖。许可证随冻结运行库的 dist-info 与 licenses 目录分发。官方 DSH SDK 使用宿主可选 peer，不包含宿主副本。

登录使用随包 Chrome Headless Shell (Chrome for Testing)。保留上游 ABOUT 和组件声明；浏览器版本与 Playwright 驱动匹配，随插件更新。

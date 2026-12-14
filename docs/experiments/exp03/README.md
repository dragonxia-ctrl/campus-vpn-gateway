# 实验 03 · 在容器网络内完成浏览器回调

2026-12-14 · [运行摘要](data/ci.json) · [GitHub Actions 日志](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/runs/49269988334/job/151585454877) · [实验程序](https://github.com/dragonxia-ctrl/campus-vpn-gateway/blob/e4e1da20a2e6c82cd55218dac056474bc5f2fb4e/tests/browser_smoke.py)

## 要验证的问题

原生 aTrust 在断开 VPN 后仍可能占用本机浏览器回调端口。如果另一个浏览器只与容器里的 aTrust 共享网络，它能否访问同一个端口号，同时不改动 Mac 的监听服务？

本实验采用 [Docker 的容器网络共享模式](https://docs.docker.com/engine/network/#container-networks)。临时 ARM64 运行器先从固定摘要的 Debian 基础镜像构建 Firefox ESR 和 TigerVNC。构建阶段需要下载发行版软件包。随后创建没有外部网络接口的测试容器，只在其 IPv4 回环地址上监听 54631 端口。Firefox 以非特权用户共享该网络，浏览器打开只用于测试的本地 HTTP 地址。没有使用真实学校域名、账号、令牌或 VPN 客户端。

## 结果

| 检查 | 结果 |
|---|---|
| ARM64 构建与启动 | Firefox 镜像构建成功，独立桌面就绪 |
| 显示通道 | 在主机回环地址建立连接，读到 RFB 3.8 握手，服务只提供 VNC 口令认证 |
| 网络路径 | 模拟服务收到 Firefox 对指定测试路径的 GET 请求。未将回调端口发布到主机 |
| 退出行为 | 浏览器容器停止后，模拟网关容器仍在运行 |

在自己的 GitHub 托管运行器上可通过 `browser-check` 工作流复现。每次重新构建时的软件包版本可能变化。

## 限制

本实验只检查回调可达性、显示握手与容器生命周期。测试服务不执行身份认证。TLS、真实学校的页面跳转、登录授权、设备策略、集群访问和双 VPN 共存仍需分别验证。共享网络允许浏览器访问 VPN 容器可到达的其他地址。只为本人获授权的登录打开这个浏览器，完成后及时关闭。参见[安全边界](../../../SECURITY.md#optional-browser-for-web-authentication)。

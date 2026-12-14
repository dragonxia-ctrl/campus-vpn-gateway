# 实验 02 · 原生 ARM64 镜像准备与 macOS 网络检查

2026-12-14 · [固定版本的测试程序](https://github.com/dragonxia-ctrl/campus-vpn-gateway/blob/3585006a1c37e55376ba7b0f83b88fd8df15b191/tests/image_contract.py) · [ARM64 运行摘要](data/arm64.json) · [完整日志](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/runs/49266999262/job/151575216482)

## 镜像验证

本次检查针对[社区图形版 aTrust 的 Linux ARM64 清单](https://hub.docker.com/layers/hagb/docker-atrust/latest/images/sha256-60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875)。清单的 SHA-256 为 `60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875`。本地 Docker 镜像 ID 由引擎单独解析。

在一次性 Ubuntu ARM64 运行器上，两次执行指定摘要的准备过程。第二次直接复用缓存，返回的镜像 ID 与第一次及 Docker 检查结果一致。测试创建了一个禁用网络、移除全部 Linux capabilities、文件系统只读且未启动的容器。程序流式查看导出的文件列表和相关文件内容，没有把镜像文件解包到主机目录。

| 检查项 | 观察结果 |
|---|---|
| 平台与默认命令 | `linux/arm64`，`start.sh` |
| 客户端和登录依赖 | 找到文件名包含 aTrust 的可执行文件，以及 TigerVNC 服务端和密码工具 |
| 启动脚本 | 存在读取显示凭据和处理 5901 端口的相关文本 |
| SSH 转发依赖 | 存在 `ip`，`socat` 二进制包含绑定网卡相关字符串 |
| 容器状态 | 检查结束仍为 `created`，未启动镜像中的程序 |

上游发布物未随仓库分发。文件和字符串检查无法确认动态库、程序运行、镜像可信性或学校端兼容性。固定清单用于复现，部署前还需要独立核查来源、版本及学校的客户端要求。需要复测时在 GitHub Actions 手动运行 `arm64-image-check`。该工作流只使用一次性运行器。

## 网络检查

[测试程序](../../../tests/test_network.py)用模拟的 macOS 命令输出来验证防护逻辑。运行 `python -m unittest tests.test_network -v` 即可复现，不依赖学校网络。

| 输入变化 | 预期及实测行为 |
|---|---|
| IPv4 新增一条覆盖半个地址空间的路由，原默认路由保留 | 在 SSH 前拒绝 |
| 新增 IPv6 默认路由、DNS 服务器或代理设置变化 | 各自均在 SSH 前拒绝 |
| 关键配置缺失 | 拒绝保存不完整的基线，拒绝继续受保护的操作 |
| 临时邻居缓存变化 | 忽略该变化，允许一次模拟健康检查 |
| 健康检查期间路由改变，SSH 同时失败 | 再次比较，报告网络变化 |
| 基线缺失或变化 | 受保护的启动不会执行，不调用停止操作 |

基线只在私有配置目录保存随机盐和各类摘要，测试还检查了禁止覆盖及明文隐私字段。测试运行见 [Python 3.13](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/runs/49267467639/job/151576825903) 和 [Python 3.10](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/runs/49267467639/job/151576826118)。

## Mac 实机启动

在 Apple Silicon 主机上，通过本机终端分别执行 `cvg image --pull`、`cvg baseline`、`cvg init --from-ssh ALIAS --arm64` 和 `cvg start --baseline initial`。操作者确认镜像平台为 Linux ARM64，启动返回本地回环 VNC 地址，`host_network_matches` 为真。额外读取一次本机的 IPv4 和 IPv6 路由表并在本地比较，两组摘要与基线均一致。私有配置目录权限为 0700，基线、配置、状态和显示凭据文件权限为 0600。

本节只记录启动时的观察，未包含任何主机标识、真实配置、网络摘要或凭据。启动返回显示地址无法证明桌面已就绪或校园 VPN 已登录。

## 验收范围

这些结果覆盖镜像结构、缓存和对输入变化的响应。它们不能确定两个 VPN 能否共存。真实部署要按[操作指南](../../usage.md#acceptance-and-recovery)在 Mac 上建立基线，在容器中完成本人登录，然后核对现有外部服务和启动前后的网络设置，最后通过受保护的只读 SSH 检查。采样之间的短时变化、进程独立代理及外层路径策略仍需单独观察。不要发布实际地址、令牌、登录画面、基线或个人配置。

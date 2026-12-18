<h1 align="center">Campus VPN Gateway</h1>

<p align="center">
  <a href="README.md"><img src="docs/assets/en.svg" alt="Switch to English" height="24"></a>
  &nbsp;
  <a href="https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml"><img src="https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml/badge.svg" alt="持续集成" height="24"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-16675c" alt="MIT 许可" height="24"></a>
</p>

<p align="center">在 Docker 中运行 aTrust，在 macOS 或 Linux 上通过 SSH 登录校园集群、查看 Slurm 队列。</p>

![本机 OpenSSH 通过 Docker 将连接交给 aTrust 隧道，从集群登录节点的 SSH 端口 22 查询队列。](docs/assets/architecture.zh-CN.svg)

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#mac-原生作业面板">Mac 原生作业面板</a> ·
  <a href="docs/usage.md">操作指南</a> ·
  <a href="docs/usage.md#local-http-api">API</a> ·
  <a href="SECURITY.md">安全说明</a>
</p>

如果日常 VPN 和校园 VPN 争用同一条路由，可以把 Linux 版 aTrust 放进容器。`cvg` 只把指定集群的 SSH 连接送入这个容器。SSH 私钥留在本机，服务器公钥也由本机 OpenSSH 校验。

**哪些设置保持不变？** 网关程序不改写宿主机路由、DNS、系统代理或 SSH 配置。连接前会核对容器身份和目标路由，再把转发进程绑定到指定的 VPN 网卡。检查失败即停止，不会改走直连，也不对外开放通用代理。

**两条 VPN 还会相互影响吗？** [Docker Desktop 的出站流量](https://docs.docker.com/desktop/features/networking/)仍经宿主机网络，外层 VPN 可能影响延迟。在[一次 Apple Silicon Mac 实测](docs/experiments/exp04/README.md)中，两个 VPN 同时在线，关闭临时登录浏览器后仍能查询 Slurm。

## 快速开始

**开发预览** · macOS 或 Linux · Python 3.10+ · OpenSSH · 支持 Linux 容器和 TUN 设备的本地 Docker 引擎。命令行工具运行时无需第三方 Python 包。

先确认学校允许在容器中运行客户端。只使用本人获授权的账号和已独立核实的 SSH 主机公钥。首次测试请选择没有重要任务依赖校园 VPN 的时段。

### 1. 安装并检查本机环境

把 `campus-login` 换成已信任的 SSH 别名。它应指向**一个数字 IPv4 地址，端口为 22**。请事先在 `~/.ssh/known_hosts` 中登记该 IP 对应的主机公钥。

```bash
cd ~
git clone https://github.com/dragonxia-ctrl/campus-vpn-gateway.git
cd campus-vpn-gateway
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
cvg doctor --from-ssh campus-login
```

单独运行 `cvg doctor` 只检查本机 Docker 信息。加上 SSH 别名还会检查密钥文件权限和主机公钥记录。两种用法都不会启动容器、下载镜像或登录集群。镜像标签和公钥记录仍需自行核实。

### 2. 选择一种镜像

先按学校要求审查[社区镜像的来源和版本](https://hub.docker.com/r/hagb/docker-atrust/tags)。本项目不分发客户端和镜像。

**在 Apple Silicon 等原生 ARM64 环境中**，`cvg image` 只在本机检查[固定摘要对应的镜像](https://hub.docker.com/layers/hagb/docker-atrust/latest/images/sha256-60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875)。下面的命令仅在镜像缺失时下载，约 787 MB。按摘要下载的镜像可能没有标签。

```bash
cvg image --pull
cvg init --from-ssh campus-login --arm64
cvg plan
```

<details>
<summary>改用其他获准的本地镜像</summary>

将 `ATRUST_IMAGE` 设为已审核的[兼容图形界面镜像](docs/usage.md#one-profile-one-destination)。把 `utun7` 换成**容器内**的实际隧道网卡名。

```bash
IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$ATRUST_IMAGE")
cvg init --from-ssh campus-login --image "$IMAGE_ID" --tunnel utun7
cvg plan
```

</details>

`init` 通过 `ssh -G` 读取主机、账号和第一项密钥路径，不复制私钥，也不覆盖已有配置。请用 `cvg plan` 核对网卡名，默认为 `utun7`。只有需要在宿主机开放网页回调端口时才在初始化时加 `--web-callback`。隔离浏览器无需这个选项。

### 3. 启动 aTrust

**macOS** 上请保留日常网络，先断开原生校园 VPN。首次启动前用第一行记录 `initial` 基线。日后启动时复用这份基线，跳过第一行。

```bash
cvg baseline
cvg start --baseline initial
./login.command
```

在未共享、未录屏的终端里记下 8 位桌面密码，区分大小写。按回车隐藏密码，在弹出的「屏幕共享」中输入密码。无需开启 Mac 的屏幕共享服务。

**Linux** 上启动网关后，用 VNC 客户端打开 `cvg login` 输出的本机地址。桌面密码默认保存在 `~/.config/campus-vpn-gateway/login.secret`。

```bash
cvg start
cvg login
```

在容器桌面打开 aTrust，按学校流程亲自完成登录和多因素认证。不要分享密码、登录链接或验证码。若提示前往浏览器，请先完成[浏览器认证](#浏览器认证)。

### 4. 验证连接并查看队列

**macOS** 上运行 `cvg verify --health`，它会在 SSH 和 Slurm 只读检查前后对比 IPv4、IPv6 路由、DNS 和代理设置。确认 `host_network_matches`、`ssh`、`slurm` 均为 `true`，并检查日常应用能否继续联网。**Linux** 上使用 `cvg health`。

| 操作 | 命令 |
| --- | --- |
| 检查网关容器状态 | `cvg status` |
| 查看自己排队或运行中的作业 | `cvg jobs` |
| 查看 Slurm 分区 | `cvg resources` |
| 打开交互式 SSH | `cvg shell` |
| 关闭相关会话后停止网关 | `cvg stop --confirm` |

队列为空无法说明历史作业是否成功。停止网关会中断连接，保留容器、网络、卷和配置，不会取消 Slurm 作业。

## Mac 原生作业面板

需要 macOS 14 或更高版本、Xcode 命令行工具和按上文安装的项目与虚拟环境。把 `initial` 换成实际保存的基线名，执行一次安装命令。

```bash
cd ~/campus-vpn-gateway
.venv/bin/python -I mac/install.py --baseline initial --queue-first
```

安装程序会在桌面新建「**Campus Panel.app**」，不会替换旧版。加上 `--queue-first` 后，每次打开或重新连接都会通过 SSH 执行一次 `squeue --me`。省略该选项会先打开 HTTPS 作业网页。

**休眠后恢复**　如果你用 macOS 系统设置里的全隧道 IPsec VPN 访问外网，可在安装命令中加上 `--outer-vpn`。升级已有项目时先运行 `.venv/bin/python -m pip install .`。该选项要求外层 VPN 为 IPv4 主出口，普通 Wi-Fi、分流 VPN 和其他类型的隧道请用默认模式。

1. 在系统设置里连上外层 VPN。首次打开时核对 Wi-Fi、VPN 和外网，确认变化符合预期后点「Remember and Continue」。临时使用请选「Use Once」。不确定时取消。
2. 保持面板打开。Mac 休眠时面板暂停，保留校园网关。唤醒后手动连回外层 VPN，面板会等待连续三次检查一致，再检查校园隧道并恢复首页。校园登录过期时点「Open aTrust」。面板不会代你切换 VPN 或重新提交作业。
3. 面板会分别核对物理网络和外层 VPN。首次使用家庭 Wi-Fi、手机热点或有线网络时，请确认当前组合。切回已记住的组合、同一子网内 DHCP 换址或隧道地址变化时可自动恢复。VPN 服务或服务器、DNS、代理和其他路由有陌生变化时仍需确认。
4. 1.2 版记录缺少物理网关标识，升级后需重新确认一次。无法核对网关时只能临时使用。面板不读取 Wi-Fi 名称，网关特征也不能证明网络可信。每组基线最多记住 8 种组合。要撤销记录，请退出面板，将 `~/.config/campus-vpn-gateway/` 下的 `panel-network-*.json` 移出该目录。原基线和 CLI 检查不变。

**在面板里登录**　如果学校使用下文所述的 CAS 地址，安装时加上 `--cas-host vpn.example.edu`，将示例域名换成学校的官方 VPN 域名。

1. 点右上角「Open aTrust」。网关停止时，按钮显示「Start and Sign In」。
2. 在面板里的 aTrust 选择统一身份认证，确认条款后点 **Log In**。面板会自动打开学校登录页。
3. 核对域名后扫码或完成学校要求的验证。检测到校园路由建立后，面板会关闭临时浏览器并重新连接。若登录前路由就已存在，可点「Return to Panel」。

全程在同一窗口完成，无需打开终端或输入桌面密码。登录窗口限时约 15 分钟。若登录请求已过期，可点「Back to aTrust」重新发起。

| 按钮 | 功能 |
| --- | --- |
| My Queue | 刷新最多 100 条作业的编号、状态和已运行时间。⌘R 可刷新安装时选定的首页。 |
| Jobs Website | 通过 HTTPS 端口 443 打开同一主机的 `/jobs`。 |
| Reconnect | 登录后重新检查网络并建立连接。 |
| School Sign In / Open aTrust | 在面板里打开 aTrust，配置了学校域名时自动衔接浏览器。 |
| More | 打开备用桌面、备用网页或管理网关。停止网关前会要求确认。只关闭面板会保留 VPN。 |

<details>
<summary>面板选项、SSH 报错和网页证书</summary>

- `--alternate-baseline before-login` 允许启动时额外核对一份已保存的基线。匹配后本次会话只认这一份。仅在确认网络变化符合预期时，才选择临时使用当前网络。内存中的临时记录无法验证此前的变化。
- 支持下文统一认证格式的学校可以加 `--cas-host vpn.example.edu` 显示「School Sign In」按钮。应用包内含个人配置，请勿分发。`--tuna` 只影响 Firefox 镜像构建。
- 面板内登录沿用本次网络确认。仅「More」中的备用浏览器会单独核对网络。若终端列出网络变化，仅当变化符合预期、外网正常时才输入 `1` 并回车。直接回车取消。
- 如果网关在 SSH 握手前连接 22 端口超时，面板会重新核对网关和 VPN 路由，再试一次。`tcp-timeout` 表示两次连接均超时（先等 10 秒，再等 25 秒）。请核对校园 VPN 能否访问登录节点的 SSH 服务。作业网页的 443 端口有响应，也不能确认 22 端口可用。
- `ssh-timeout` 表示等待 SSH 首次响应超时。`slurm-timeout` 表示 SSH 已发送队列命令，但结果未及时返回。面板不会自动重试身份验证或重发已发送的命令。
- 遇到 `auth` 或 `agent` 时检查账号和本机密钥是否已解锁。SSH 代理不会转发到集群。遇到 `host-key` 请先向管理员核对主机身份。
- 原生窗口没有 15 分钟倒计时，网站和 VPN 登录仍可能过期。网页加载计时包含服务端响应和页面资源，不能单独判断 VPN 延迟。
- 原生网页只允许同一个 HTTPS 来源。队列报 `tcp-timeout` 后，点「Jobs Website」会先检查 443 端口和 TLS 证书。遇到 TLS 错误或等待 15 秒仍未收到网页内容时，也会触发检查。检查使用本机 CA 文件核验证书与 IP，不发送 HTTP 请求。证书错误时请向管理员核实域名与证书，不要跳过校验。此时仍可点「My Queue」通过 SSH 查询 Slurm 队列。
- 作业网页需要跨站登录时，可点「More → Open Jobs in Firefox」打开临时 Firefox，也可以在 VPN 登录后运行 `./browser.command --jobs`。它在启动时检查路由，只设定起始页面。浏览器可以访问其他站点，网页也可能提供修改作业的操作。

</details>

## 浏览器认证

以下步骤适用于命令行和备用入口。使用上面的面板内登录时可跳过本节。

在 macOS 上，如果 aTrust 要求浏览器认证，请保持网关运行，把 `vpn.example.edu` 换成经核实的学校 VPN 域名。只填写域名。脚本会核对 `initial` 基线，首次使用 Docker BuildKit 构建 Firefox ESR 镜像。

```bash
./browser.command vpn.example.edu
```

1. 看到「Firefox 已准备好」后按回车。记下**新生成的**桌面密码，再按回车，在「屏幕共享」里输入密码。
2. 核对域名和证书，按学校流程登录。遇到证书警告或意外的安装提示，请先停止操作。
3. 确认 aTrust 已连接后，在启动浏览器的终端输入 `q` 再回车，只关闭临时浏览器。单按回车会保持浏览器打开。会话限时约 15 分钟，退出时丢弃临时浏览器配置。

<details>
<summary>统一身份认证、下载慢或网络发生变化</summary>

**反复跳到客户端下载页。** 如果学校使用 `https://vpn.example.edu/passport/v1/public/casLogin`，请先在 aTrust 重新发起统一身份认证，保留弹出的地址窗口，再运行 `./browser.command vpn.example.edu --cas`。脚本核对[客户端最后一条登录请求](https://github.com/docker-easyconnect/docker-easyconnect/blob/master/docker-root/usr/bin/xdg-open)的来源和路径后交给 Firefox。不要复制或分享该链接。过期后在 aTrust 重新发起。

如果 `lang` 为空、`sfDomain` 匹配且没有其他参数，本地选择页会提供「Use Chinese」（`zh-CN`）、英文、学校 VPN 首页和原始请求。其他请求保持原样。若学校提示语言参数错误，可后退到选择页。

**下载较慢。** 加上 `--tuna` 可在 Debian 官方源及安全更新源之外增加[清华大学镜像站](https://mirrors.tuna.tsinghua.edu.cn/help/debian/)。APT 仍会校验签名和软件包哈希。镜像站能看到软件包请求，构建参数不含学校域名。请勿同时运行两次构建。

**主动切换过网络或 VPN 节点。** 只使用一次时，可通过面板按钮核对网络。命令行可用 `--review-baselines initial` 或 `--review-baselines before-login,initial`。默认模式和 `--baseline` 仍要求严格匹配。若需保存新记录，请在容器内 aTrust 尚未登录时检查日常应用联网情况。若清楚变化原因，可保留 `initial` 并单独记录一次登录前基线。原因不明时先排查。

```bash
cvg baseline --name before-login
./browser.command vpn.example.edu --baseline before-login
cvg verify --name before-login --health
```

最后一行在登录完成后执行。后续打开浏览器时沿用 `--baseline before-login` 和先前选择的 `--tuna`，包括使用 `--jobs` 时。新基线只能比较记录之后的网络变化，原基线不会被自动覆盖。

</details>

## 本地 API 与测试

`cvg serve` 在本机 Unix 套接字上启动带令牌认证的 HTTP API，默认只读。提交作业需要单独启用、核对已审核模板的摘要并提供请求编号。详见[接口和失败恢复指南](docs/usage.md#local-http-api)。

离线测试使用临时环境和模拟调度器，不登录 VPN、不读取真实集群凭据，也不提交作业。

```bash
python -m unittest discover -v
python -m tests.replay --check
```

[SSH 隔离实验](docs/experiments/exp01/README.md) · [ARM64 镜像检查](docs/experiments/exp02/README.md) · [浏览器回调实验](docs/experiments/exp03/README.md) · [Mac 双 VPN 实测](docs/experiments/exp04/README.md)

## 致谢与许可

本项目为独立社区工具。感谢 [docker-easyconnect](https://github.com/docker-easyconnect/docker-easyconnect)、[multi-vpn-gateway](https://github.com/coxenlab/multi-vpn-gateway) 和 [atrust-surge-bridge](https://github.com/hhh2210/atrust-surge-bridge) 提供实现参考。[MIT 许可](LICENSE)仅覆盖本仓库的原创代码。

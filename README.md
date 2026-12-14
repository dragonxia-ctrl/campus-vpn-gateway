# Campus VPN Gateway

[![CI](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-16675c)](LICENSE)

Run the Linux aTrust client in Docker and reach a single SSH and Slurm endpoint from the host. Python 3.10+, Docker and OpenSSH. No Python runtime dependencies.

**开发预览** · [使用与 API](docs/usage.md) · [安全边界](SECURITY.md) · [SSH 隔离实验](docs/experiments/exp01/README.md) · [ARM64 镜像与网络检查](docs/experiments/exp02/README.md) · [浏览器回调实验](docs/experiments/exp03/README.md) · [Mac 双 VPN 实测](docs/experiments/exp04/README.md)

在 Mac 上保留现有网络配置，把学校的 aTrust 客户端放进 Linux 容器。只有显式使用 `cvg` 的集群 SSH 连接会请求这个通道。项目不写宿主机路由、DNS、系统代理或 SSH 配置。

```text
  macOS / Linux                  Docker container              Campus
  ┌────────────────────────┐     ┌───────────────────────┐     ┌─────────────┐
  │ CLI ─┐                 │     │                       │     │             │
  │ API ─┴─ OpenSSH ───────┼────►│ socat ──► aTrust TUN ─┼────►│ SSH :22     │
  │ keys + known_hosts     │     │                       │     │ Slurm       │
  └────────────────────────┘     └───────────────────────┘     └─────────────┘
                         docker exec -i
```

SSH 私钥和主机公钥检查留在本机。每次连接前都检查容器标识、网络成员、端口绑定和到目标的容器路由。转发进程再绑定指定的 VPN 网卡。检查失败就停止，程序没有直连重试分支。没有对外发布通用 SOCKS 或 HTTP 代理。

**[Mac 实测](docs/experiments/exp04/README.md)** · 在一台保留原 VPN 的 Apple Silicon Mac 上，隔离浏览器完成了校园统一认证。退出临时浏览器后，网关仍可通过 SSH 查询 Slurm。主机路由、DNS 和代理设置在检查时与登录前记录一致。

**限制** · [Docker Desktop 的出站流量](https://docs.docker.com/desktop/features/networking/)仍可能经过宿主机 VPN。单次实测无法保证其他网络或客户端策略兼容。当前版本支持一个数字 IPv4 目标、Linux TUN 路由、SSH 端口 22 及可选的[原生作业面板](#mac-原生作业面板)端口 443。

## 快速开始

先确认学校允许在 Linux 容器内使用官方客户端。只使用本人获授权的账号、设备和服务器。首次验证建议在无活动计算任务的时段进行。

```bash
git clone https://github.com/dragonxia-ctrl/campus-vpn-gateway.git
cd campus-vpn-gateway
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
cvg --help
```

### 1. 离线检查

```bash
python -m unittest discover -v
python -m tests.replay --check
```

测试使用临时目录、模拟调度器、OpenSSH 配置解析和本机套接字。不会读取真实集群凭据、发起 VPN 登录或提交作业。

### 2. 检查本机环境

```bash
cvg doctor
cvg doctor --from-ssh campus-login
```

第一条命令只读检查本地 Docker 引擎和常见的 aTrust 镜像标签。第二条命令可选，把 `campus-login` 替换为你已信任的 SSH 别名，额外检查身份文件权限及主机公钥记录是否存在。两者均不会创建配置、拉取镜像、启动容器或尝试登录。标签匹配不代表镜像已获信任，公钥记录也需要你独立核实。

### 3. 绑定已审核的本地镜像和 SSH 别名

使用兼容 [docker-easyconnect](https://github.com/docker-easyconnect/docker-easyconnect) 的 aTrust GUI 镜像。先审查来源，按学校要求选择版本，核对[发布摘要和平台](https://hub.docker.com/r/hagb/docker-atrust/tags)。第三方客户端和镜像均未随本项目分发。

在 Apple Silicon 等原生 ARM64 环境，可选择[本项目做过静态检查的社区镜像](https://hub.docker.com/layers/hagb/docker-atrust/latest/images/sha256-60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875)。`cvg image` 只查询本地。明确指定 `--pull` 时才会按固定摘要下载缺少的镜像，约 787 MB。不会启动客户端。按摘要获取的镜像可以没有标签，此时以 `cvg image` 的结果为准。静态检查不能代替学校的许可和安全审查。

```bash
cvg image --pull
cvg init --from-ssh campus-login --arm64
cvg plan
```

已有其他获准的本地镜像时，可改用以下方式初始化。两种方式只需选择一种。

下面的 `campus-login` 代表你已信任的 SSH 别名。准备好 `~/.ssh/known_hosts` 中的目标 IP 主机公钥。将 `ATRUST_IMAGE` 设为已审核的本地镜像引用。

```bash
IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$ATRUST_IMAGE")
cvg init --from-ssh campus-login --image "$IMAGE_ID" --tunnel utun7
cvg plan
```

`init` 仅通过本机 `ssh -G` 读取主机、账号及第一项 IdentityFile，写入私有配置目录，不复制密钥。只使用可信 SSH 配置。请确认网卡名为容器内实际使用的设备，Mac 上的编号可能不同。需要网页回调时，初始化时加 `--web-callback`。已有配置不会被覆盖。

### 4. 登录并做只读检查

macOS 首次验收建议保留宿主机日常网络，确认原生校园 VPN 已断开并且学校允许使用容器客户端。先保存启动前的网络配置摘要，再用这份记录检查启动前后是否一致。

```bash
cvg baseline
cvg start --baseline initial
cvg login
```

其他平台可使用以下命令直接启动。已在 macOS 上按上述步骤启动时跳过此处。

```bash
cvg start
cvg login
```

在 Mac 上，如果已按上面的步骤安装到项目的 `.venv`，可直接在项目目录的终端运行以下命令。

```bash
./login.command
```

1. 在自己的终端记下 8 位桌面密码，区分大小写。按回车隐藏密码并打开「屏幕共享」。不要在录屏、共享终端或开启会话记录时运行。
2. 在连接窗口输入这 8 位密码。无需打开 Mac 的屏幕共享服务。其他平台可用 VNC 客户端打开 `cvg login` 输出的本机地址，显示密码保存在私有配置目录的 `login.secret`。
3. 在容器桌面里打开 aTrust，按学校流程完成登录和多因素认证。不要向别人发送桌面密码、学校口令或验证码。登录窗口启动不代表集群已通。

### 5. 需要浏览器认证时

如果已登录成功，跳过本节。如果 Mac 原生 aTrust 仍占用浏览器回调端口，直接在 Mac 浏览器打开 VPN 页面可能会启动原生客户端。可以在项目目录运行以下命令，把示例域名换成学校官方 VPN 域名。请只填域名，不要附带登录参数。

```bash
./browser.command vpn.example.edu
```

1. 该命令需要已运行的网关和启动前的 `initial` 基线。首次使用 Docker 构建 Debian 与 Firefox ESR 镜像，需要互联网和本地磁盘空间。
2. 看到「Firefox 已准备好」后，等你方便登录时再按回车。这时才启动浏览器并显示新的 8 位桌面密码。记下密码，再按一次回车，在弹窗中输入它。请检查域名与证书，按学校流程登录。若页面提示安装新客户端或出现证书错误，先停下检查。
3. 保持终端打开。确认容器内 aTrust 已连接后，回到启动浏览器的终端输入 `q` 并按回车，只关闭这次的临时浏览器。单按回车会保持浏览器打开。会话限时约 15 分钟。临时浏览器使用内存文件系统保存用户配置，不能用来保存下载文件。详见[网络和数据边界](SECURITY.md)。

如果 Debian 下载较慢，可以运行 `./browser.command vpn.example.edu --tuna`。这个选项仅在构建时增加[清华大学镜像站](https://mirrors.tuna.tsinghua.edu.cn/help/debian/)，同时保留 Debian 官方源和安全更新源。APT 仍会校验发行版签名和软件包哈希。镜像站能看到软件包请求，构建参数不含学校域名。不要同时运行两次构建。

如果 VPN 首页反复转到客户端下载页，先在 aTrust 选择统一身份认证，点一次登录并保留弹出的地址窗口。只有当学校入口使用 `https://vpn.example.edu/passport/v1/public/casLogin` 这一路径时，才使用 `./browser.command vpn.example.edu --cas`。将示例域名换成学校官方域名。脚本从网关内[客户端打开地址的记录](https://github.com/docker-easyconnect/docker-easyconnect/blob/master/docker-root/usr/bin/xdg-open)读取最后一条，核对 HTTPS、域名和路径，把原始请求发送到临时 Firefox。不要复制、截屏或分享该地址。若登录请求过期，在 aTrust 重新发起统一认证。

若客户端只提供空的 `lang` 和匹配的 `sfDomain`，浏览器先显示本地选择页。点「中文登录」填入 `zh-CN`，也可选择英文、学校 VPN 首页或保留原始请求。语言格式由学校服务决定。如果页面明确提示参数错误，可后退到选择页。带其他参数的请求不会改写。

**如果期间主动换过网络或 VPN 节点**，先确认外网正常、容器里的 aTrust 尚未登录，且知道网络变化的原因。此时可以保留 `initial`，为登录过程单独记录一份基线。下面的第一行只执行一次。如果变化原因不明，先排查，不要新建基线。

```bash
cvg baseline --name before-login
./browser.command vpn.example.edu --baseline before-login
```

如先前使用了 `--tuna`，请在第二行继续加上它，以便复用同一构建缓存。登录后使用 `cvg verify --name before-login --health`。这只能验证从记录新基线起的网络状态，不能证明换节点前后没有变化。浏览器脚本不会自动创建或覆盖基线。

### Mac 原生作业面板

macOS 14 及以上版本可使用本机 WebKit 显示作业网页。需要 Xcode 命令行工具、位于 `~/campus-vpn-gateway` 的项目和已安装的 `.venv`。用实际保存的基线名安装。只有备用 Firefox 需要镜像选项 `--tuna`。

```bash
cd ~/campus-vpn-gateway
.venv/bin/python -I mac/install.py --baseline before-login --tuna
```

安装程序在桌面新建「集群面板.app」，不会替换旧版。双击后默认打开已配置主机的 HTTPS `/jobs`。如果平时只关注队列，或网页证书暂时无法验证，安装时加 `--queue-first`。这样每次打开面板或重新连接都会通过 SSH 查询一次个人队列，点「作业网页」才访问网站。⌘R 刷新安装时选定的首页。

面板自身没有 15 分钟的倒计时，网站和校园 VPN 仍可能让登录过期。关闭面板后，重新打开网页可能需要再次登录。

可选安装参数 `--alternate-baseline initial` 允许启动时额外核对一份已知基线。匹配后会话只认这一份，运行中不自动切换。若学校符合上文的统一认证格式，可加 `--cas-host vpn.example.edu` 显示「统一认证」按钮。域名保存在本机应用包中，不要分发个人构建。

- **我的队列**通过已核验主机密钥的 SSH 运行一次 `squeue --me`，显示最多 100 条作业的编号、状态和已运行时间。再点一次刷新。空队列仅表示当前没有查到作业，不代表历史作业执行成功。查询时显示等待秒数。本机 SSH 客户端可使用当前登录会话的 SSH 代理为已配置的密钥签名，不向集群转发代理。
- 如显示 `ssh-timeout`，先确认校园 VPN 在线，稍后再试。`slurm-timeout` 表示 SSH 已发送命令，但没有及时返回结果。`agent` 或 `auth` 时检查本机密钥和账号。`host-key` 时先联系管理员核对主机身份，保留现有记录。
- **作业网页**返回原网址。**重新连接**重建临时会话并重新检查网络。关窗口只关闭面板。
- **启动网关**请求启动受管容器。**aTrust 登录**打开校园客户端桌面。若学校要求统一认证，请使用下文的隔离 Firefox。在客户端确认登录后点「重新连接」。
- **停止网关**要另行确认，会中断该网关承载的连接。面板不会自动取消集群作业。
- 启动时如网络有变化，先核对变化与外层 VPN、Wi-Fi 是否相符。原因不明请取消。确认后可以只在本次会话使用当前网络记录，不能据此判断登录前后网络是否有变化。原基线和 CLI 校验不受影响。无法读取网络设置时拒绝连接。
- 原生窗口只接受同一 HTTPS 主机。跨站登录或依赖其他域名的页面可用「备用网页」。遇到 TLS 错误时，面板会通过同一网关，用本机 CA 文件独立检查 HTTPS 握手和 IP 身份。WebKit 使用的信任策略可能与此不同。该检查不发送网页请求或账号信息。请向管理员核对服务域名、证书和签发机构，不要跳过验证。

面板底部的加载耗时从网页开始导航计时，包括连接、服务端和页面资源加载，不能单独判断 VPN 延迟。本机显示省去了 VNC 画面传输。容器中的 aTrust 仍使用 Docker Desktop 在 Mac 上的出站路径。在双 VPN 环境下，独立出口需要宿主机上获准的分流配置，或另有独立网络出口的网关。面板不改路由、代理、VPN 或防火墙规则。

### 查看集群作业网页

如果学校把作业面板放在同一台集群主机的 HTTPS `/jobs`，可在容器 aTrust 登录后打开独立 Firefox。只查自己的 Slurm 队列时，运行 `cvg jobs` 即可。

```bash
./browser.command --jobs
```

如使用了上文的命名基线和镜像选项，则运行 `./browser.command --jobs --baseline before-login --tuna`。目标取自已配置的集群 IPv4 地址，启动前检查目标路由。无需改 Mac 路由或系统代理。这个入口只设定起始页面，浏览器可以访问网关网络中的其他地址。请核对证书和网站，遇到证书警告就停止并联系管理员。不要把登录链接或密码写进命令。

独立浏览器使用临时配置，可能需要重新登录网页。查看完毕，在终端输入 `q` 再按回车。会话限时约 15 分钟，不影响已登录的网关。

### 6. 验证集群和外网

macOS 登录后运行 `cvg verify --health`。如果路由、DNS 或代理已经变化，或者关键配置无法读取，程序会在连接 SSH 前停止。检查结束后再次对比。只有确认外网和现有应用也能继续使用，才可认为这次共存验收通过。遇到异常请先查看 `cvg status`。工具不会自动关闭任何 VPN 或回滚系统配置。

没有使用 macOS 基线时，可以单独使用 `cvg health`。其余两条命令按需查询。

```bash
cvg health
cvg resources
cvg jobs
```

健康检查实际验证 SSH 主机公钥、账号登录、Slurm 命令和当前用户队列。使用 `cvg shell` 打开交互式 SSH。退出 shell 后，按需运行 `cvg stop --confirm`。它只向受管容器请求优雅停止，不删除容器、网络、卷或配置。

## 接口与作业

`cvg serve` 启动带令牌的本地 Unix Socket API，默认只读。已审核作业需要独立启用、文件摘要匹配和请求编号。详见[配置、接口、失败恢复和验收步骤](docs/usage.md)。

本项目为独立的社区工具。感谢 [docker-easyconnect](https://github.com/docker-easyconnect/docker-easyconnect)、[multi-vpn-gateway](https://github.com/coxenlab/multi-vpn-gateway) 和 [atrust-surge-bridge](https://github.com/hhh2210/atrust-surge-bridge) 提供实现参考。[MIT 许可](LICENSE)只覆盖本仓库的原创代码。

<h1 align="center">Campus VPN Gateway</h1>

<p align="center">
  <a href="README.zh-CN.md"><img src="docs/assets/zh-CN.svg" alt="Chinese" height="24"></a>
  &nbsp;
  <a href="https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml"><img src="https://github.com/dragonxia-ctrl/campus-vpn-gateway/actions/workflows/ci.yml/badge.svg" alt="Gateway CI" height="24"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-16675c" alt="MIT license" height="24"></a>
</p>

<p align="center">Run aTrust in Docker. Access your campus cluster from macOS or Linux with SSH and Slurm.</p>

![A queue query passes from local OpenSSH through Docker and the aTrust tunnel to one campus login node on port 22.](docs/assets/architecture.svg)

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#macos-jobs-panel">macOS jobs panel</a> ·
  <a href="docs/usage.md">Operator guide</a> ·
  <a href="docs/usage.md#local-http-api">API</a> ·
  <a href="SECURITY.md">Security</a>
</p>

When your work VPN and campus VPN compete for the same routes, you can run the Linux aTrust client in a container. The `cvg` command sends SSH traffic for one configured cluster through that container. Your private key and host key checks stay on your computer.

**What stays local?** The controller does not edit host routes, DNS, system proxy settings or SSH configuration. It checks the container and route before connecting, then binds the relay to the VPN interface. If a check fails, the connection stops. There is no direct fallback or public proxy.

**Can the two VPNs still interact?** [Docker Desktop](https://docs.docker.com/desktop/features/networking/) sends outbound traffic through the host, so the host VPN can still affect latency. In [one Apple Silicon test](docs/experiments/exp04/README.md), both VPNs stayed connected and Slurm queries worked after the temporary login browser closed.

## Quick start

**Developer preview** · macOS or Linux · Python 3.10+ · OpenSSH · local Docker Engine with Linux containers and TUN support. The CLI has no third-party Python runtime dependencies.

Confirm that your institution permits a containerized client. Use an authorized account and an independently verified SSH host key. For your first test, choose a time when no active work depends on the campus VPN.

### 1. Install and check the host

Replace `campus-login` with a trusted SSH alias for **one numeric IPv4 address on port 22**. The corresponding host key must already be in `~/.ssh/known_hosts` under that address.

```bash
cd ~
git clone https://github.com/dragonxia-ctrl/campus-vpn-gateway.git
cd campus-vpn-gateway
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
cvg doctor --from-ssh campus-login
```

`cvg doctor` alone checks local Docker metadata. Adding the alias checks key file permissions and looks for the host key record. Neither command starts a container, downloads an image or logs in. A matching tag or key entry alone cannot establish trust.

### 2. Choose one image

Review the [community image](https://hub.docker.com/r/hagb/docker-atrust/tags) and your institution’s requirements first. This repository does not distribute the client or image.

**On a native Linux ARM64 engine** (including Apple Silicon), `cvg image` checks the [pinned manifest](https://hub.docker.com/layers/hagb/docker-atrust/latest/images/sha256-60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875) locally. The following command downloads it only if missing, about 787 MB. A digest-pinned image can have no tag.

```bash
cvg image --pull
cvg init --from-ssh campus-login --arm64
cvg plan
```

<details>
<summary>Use another approved local image instead</summary>

Set `ATRUST_IMAGE` to a reviewed [compatible GUI image](docs/usage.md#one-profile-one-destination). Replace `utun7` with the actual interface **inside the container**.

```bash
IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$ATRUST_IMAGE")
cvg init --from-ssh campus-login --image "$IMAGE_ID" --tunnel utun7
cvg plan
```

</details>

`init` reads the host, user and first identity path via `ssh -G`. It keeps the private key in place and refuses to overwrite a profile. Check the interface in `cvg plan`. The default is `utun7`. Add `--web-callback` at initialization only if you need a host callback port. The isolated browser works without it.

### 3. Start aTrust

**macOS** — keep your usual host network active and disconnect the native campus client first. Capture `initial` once, before the first start. On subsequent starts, reuse it and skip the first line.

```bash
cvg baseline
cvg start --baseline initial
./login.command
```

In a private terminal, note the eight-character, case-sensitive display password. Press Return and enter it in Screen Sharing. You do not need to enable the Mac’s screen sharing service.

**Linux** — start the gateway and open the local address printed by `cvg login` in a VNC viewer. The default display password file is `~/.config/campus-vpn-gateway/login.secret`.

```bash
cvg start
cvg login
```

Sign in to aTrust on the container desktop and complete MFA yourself. Keep passwords, login URLs and verification codes private. If the client asks for a browser, follow [Browser sign-in](#browser-sign-in) before continuing.

### 4. Verify the connection

On **macOS**, run `cvg verify --health`. This compares IPv4 and IPv6 routes, DNS and proxy settings before and after a read-only SSH and Slurm check. Expect `host_network_matches`, `ssh` and `slurm` to be `true`. Check that your usual apps still work. On **Linux**, use `cvg health`.

| Task | Command |
| --- | --- |
| Inspect the gateway container | `cvg status` |
| List your queued and running jobs | `cvg jobs` |
| Inspect Slurm partitions | `cvg resources` |
| Open an interactive SSH session | `cvg shell` |
| Stop the gateway after closing your sessions | `cvg stop --confirm` |

An empty queue says nothing about completed jobs. Stopping the gateway disconnects its sessions and preserves the container, network, volumes and profile. It does not cancel Slurm jobs.

## macOS jobs panel

On macOS 14 or later, install Xcode Command Line Tools and use the checkout and virtual environment from the quick start. Run this once with the name of your saved baseline.

```bash
cd ~/campus-vpn-gateway
.venv/bin/python -I mac/install.py --baseline initial --queue-first
```

The installer creates **Campus Panel.app** on the Desktop. It leaves existing copies untouched. With `--queue-first`, opening or reconnecting the panel runs one `squeue --me` query over SSH. Omit the flag to open the HTTPS jobs page first.

Use **System**, **Light** or **Dark** in the toolbar to change the panel appearance without reconnecting. The default follows macOS. The panel remembers your choice on this Mac. The aTrust desktop and school websites control their own colors.

**Resume after sleep.** Add `--outer-vpn` to the installer command if you use a full-tunnel macOS IPsec VPN as your primary IPv4 connection. When upgrading, run `.venv/bin/python -m pip install .` in the checkout first. Use the default mode for ordinary Wi-Fi, split tunnels or other VPN types.

1. Connect the outer VPN in System Settings. Verify your Wi-Fi, VPN and internet access before clicking **Remember and Continue**. Choose **Use Once** for one session. Cancel if you cannot explain the change.
2. Leave the panel open. It pauses for sleep and leaves the campus gateway running. After wake, reconnect the outer VPN yourself. The panel waits for three matching observations, checks the campus tunnel and restores the start view. If campus authentication expired, click **Open aTrust**. The panel never switches your VPN or resubmits jobs.
3. Approve each combination of physical network and outer VPN once. The panel can restore a known combination after switching between home Wi-Fi, a hotspot and Ethernet, renewing a DHCP address within the same subnet, or receiving a new tunnel address. A new VPN service, server, DNS, proxy or other route still requires review.
4. Version 1.2 saved no physical gateway identifier. Confirm once more after upgrading. Unidentified gateways allow one session only. The panel does not read Wi-Fi names. A gateway fingerprint cannot establish that a network is trustworthy. The panel remembers up to eight combinations per baseline set. To revoke approvals, quit the panel and move the `panel-network-*.json` files out of `~/.config/campus-vpn-gateway/`. Original baselines and CLI checks stay unchanged.

**Sign in inside the panel.** If your school uses the CAS path described below, add `--cas-host vpn.example.edu` to the installer command, replacing the example with the official VPN hostname.

1. Click **Open aTrust**. If the gateway is stopped, click **Start and Sign In**. If the route is already active, the button reads **School Sign In**.
2. Select the school login method in aTrust. Review the terms and click **Log In**. The school sign-in page opens in the same window.
3. Verify the domain and complete the school's authentication. When the campus route appears, the panel closes the temporary browser and reconnects. If you opened aTrust only to check an existing connection, click **Return to Panel** before opening the browser.

The login view needs no Terminal window or display password. It lasts up to 15 minutes. Leave it open after school verification. **Back to aTrust** shows the client while Firefox completes the handoff. **Open Browser** returns to the same browser. A fresh client request opens a new browser automatically. **Cancel Sign-In** closes the temporary browser.

**Signed in but still waiting for the campus route?** School authentication and cluster access are separate. Keep the browser open until the panel returns. On the main screen the panel checks again after five seconds, then slows to once every 20 seconds after four attempts. It opens your selected start view once the route is verified. The panel does not change routes or fall back to a direct connection.

- **Campus tunnel inactive** means the tunnel received traffic previously and now has no IPv4 unicast routes. Check **Open aTrust** first. If the client still claims to be connected, return to the panel and choose **Restart Gateway…** when offered. Confirm only if you can close campus connections. Sign in again if prompted.
- **Cluster route missing** means the tunnel has routes, but the configured destination has no working route through it. Check cluster access with your school. The panel leaves the gateway running.

| Control | Action |
| --- | --- |
| My Queue | Refresh up to 100 jobs with ID, state and elapsed time. ⌘R refreshes the selected start view. |
| Jobs Website | Open `/jobs` on the same host over HTTPS on port 443. |
| Reconnect | Check the network and reconnect after signing in. |
| School Sign In / Open aTrust | Open aTrust inside the panel and hand off to the browser if the school hostname is configured. |
| More | Access fallback viewers and gateway controls. Stopping requires confirmation. Closing the window leaves the VPN running. |

<details>
<summary>Panel options, SSH errors and HTTPS certificates</summary>

- `--alternate-baseline before-login` allows a second saved network at startup. The panel keeps the matching baseline throughout the session. Only accept a one-time network change if you recognize it. This in-memory comparison cannot verify earlier changes.
- `--cas-host vpn.example.edu` adds the **School Sign In** button for compatible schools. Keep this personal build private. `--tuna` affects only the Firefox build.
- The embedded login uses the panel's current network check. Only the fallback browser shortcuts in **More** check the network separately. If Terminal lists network changes, type `1` and press Return only if you recognize the changes and your usual apps still work. Return alone cancels.
- If the relay times out connecting to port 22 before SSH starts, the panel rechecks the gateway and VPN route and retries once. `tcp-timeout` means both attempts timed out (10 s, then 25 s). Check whether the login node accepts SSH over the campus VPN. An HTTPS response on port 443 alone cannot confirm this.
- `ssh-timeout` means the panel timed out waiting for the first SSH response. `slurm-timeout` means SSH sent the queue command but the result took too long. The panel never retries authentication or a command it has sent.
- For `auth` or `agent`, check the account and locally unlocked key. The SSH agent is never forwarded. For `host-key`, verify the server with your administrator before retrying.
- The native panel has no 15-minute timer. VPN and site sessions can still expire. Page timing includes the server and page resources. It cannot isolate VPN latency.
- WebKit accepts one HTTPS origin. After a queue `tcp-timeout`, clicking **Jobs Website** first checks port 443 and the TLS certificate. The panel also runs this check on a TLS error or if the page hasn't started loading after 15 seconds. The check verifies the IP against the host CA bundle and sends no HTTP request. If certificate validation fails, ask the administrator for the supported hostname and certificate. Never bypass warnings. **My Queue** uses SSH independently.
- For cross-site sign-in on the jobs portal, **More → Open Jobs in Firefox** opens the temporary Firefox browser. You can also run `./browser.command --jobs` after VPN login. This checks the route at launch and sets the initial page only. The browser can reach other sites and the portal may offer actions that modify jobs.

</details>

## Browser sign-in

These steps apply to the command line and fallback browser. Skip this section if you signed in inside the panel.

When aTrust requires web authentication on macOS, leave the gateway running. Use only the verified VPN hostname in place of `vpn.example.edu`. The helper checks the `initial` baseline and builds Firefox ESR with Docker BuildKit on first use.

```bash
./browser.command vpn.example.edu
```

1. When Firefox is ready, press Return. Note the **new** display password, press Return again and enter it in Screen Sharing.
2. Check the domain and certificate. Complete the school’s login. Stop on a certificate warning or unexpected installer prompt.
3. Once aTrust confirms the connection, type `q` and press Return in the browser terminal. This closes only the temporary browser. Pressing Return alone keeps it open. The session lasts up to 15 minutes and discards its temporary profile on exit.

<details>
<summary>Single sign-on, slow downloads or a changed network</summary>

**The portal keeps showing a download page.** If your school uses `https://vpn.example.edu/passport/v1/public/casLogin`, start a fresh single sign-on request in aTrust. Keep the link window open and run `./browser.command vpn.example.edu --cas`. The helper checks the origin and path of the [client’s last login request](https://github.com/docker-easyconnect/docker-easyconnect/blob/master/docker-root/usr/bin/xdg-open) and passes it to Firefox. Never paste or share that URL. If it expires, start again in aTrust.

For an empty `lang` and matching `sfDomain` with no other parameters, the panel requests English (`en-US`). The standalone browser helper offers **Continue in English**, **Use Chinese**, the VPN homepage or the unchanged request. Other queries pass through unchanged. The school and aTrust control the language of their own pages.

**Downloads are slow.** Add `--tuna` to use the [Tsinghua mirror](https://mirrors.tuna.tsinghua.edu.cn/help/debian/) alongside the Debian and security repositories. APT still verifies signatures and hashes. The mirror sees package requests. The build receives no school domain. Run one build at a time.

**You intentionally switched networks or VPN nodes.** For a one-time review, use the panel buttons or run the browser helper with `--review-baselines initial` or `--review-baselines before-login,initial`. The default mode and `--baseline` still require an exact match. To save a new profile, check your usual apps with the container client still signed out. If you understand the change, keep `initial` and capture a separate baseline once. Investigate unexplained changes before proceeding.

```bash
cvg baseline --name before-login
./browser.command vpn.example.edu --baseline before-login
cvg verify --name before-login --health
```

Run the last command after sign-in. Reuse `--baseline before-login` and any previous `--tuna` choice for subsequent browser launches, including `--jobs`. The new comparison covers only the period since capture. No baseline is overwritten automatically.

</details>

## Local API and tests

`cvg serve` runs a token-authenticated HTTP API over a local Unix socket. It is read-only by default. Submitting a job requires explicit enablement, a reviewed template digest and a request ID. See the [API and recovery guide](docs/usage.md#local-http-api).

Run the offline suite with temporary fixtures and a simulated scheduler. It does not log into a VPN, read real cluster credentials or submit jobs.

```bash
python -m unittest discover -v
python -m tests.replay --check
```

[SSH isolation](docs/experiments/exp01/README.md) · [ARM64 image checks](docs/experiments/exp02/README.md) · [Browser callback](docs/experiments/exp03/README.md) · [Two VPNs on macOS](docs/experiments/exp04/README.md) · Reports in Chinese

## Credits and license

This independent community project draws on [docker-easyconnect](https://github.com/docker-easyconnect/docker-easyconnect), [multi-vpn-gateway](https://github.com/coxenlab/multi-vpn-gateway) and [atrust-surge-bridge](https://github.com/hhh2210/atrust-surge-bridge). The [MIT license](LICENSE) covers the original code in this repository.

# Security model

This tool is for authorized access to a single campus login node. It does not replace institutional approval, device compliance, MFA, host verification or cluster quotas. Stop if the institution does not permit a Linux container client.

## Trusted components

- Trust the local account, its SSH configuration used for import, OpenSSH, Docker CLI and engine, the reviewed image and local scripts. Never point the gateway at a shared or untrusted Docker context. A Docker administrator can inspect the client. Do not mount the Docker socket into the VPN container.
- The isolated client receives a TUN device, NET_ADMIN, its own bridge and one read-only bind mount containing the display credential. No host networking, host VPN credentials, home directory, SSH keys or agent sockets are mounted. Docker-managed client data can survive a stop. Protect the Docker data directory.
- The controller sets empty upper- and lower-case HTTP, HTTPS, FTP, ALL and NO proxy variables at container creation to avoid copying Docker client proxy credentials. This does not change the Docker daemon or Desktop network policy. A Linux Docker engine can create its own bridge routes and packet filter rules when setting up ordinary networks.
- Login uses a random eight-character VNC credential because classic VNC uses only eight characters. VNC and the optional web callback are published on IPv4 loopback. Other local users may be able to reach loopback services. Use a trusted single-user machine and a current Docker release. Avoid untrusted clients. No universal proxy ports are published. Processes on the Docker bridge and privileged host users may still have network access to internal services.
- On Docker Desktop, the outer VPN connection can still follow the host network. See [Docker's networking model](https://docs.docker.com/desktop/features/networking/). Isolation is not a guarantee of independent Internet access. The route and [socat interface binding](https://manpages.debian.org/bookworm/socat/socat.1.en.html) protect the SSH path on compatible Linux clients. They cannot establish that a compromised VPN image is trustworthy.
- The controller checks local ownership, container ID and label, port bindings, bridge membership and tunnel selection. The default API is read-only, listens on a private Unix socket, requires a bearer token and provides no command execution endpoint. The interactive shell is CLI-only. Do not forward the control socket or login ports to a network.
- Job scripts run with your remote account's permissions. Hash approval protects file contents only. Review dependent scripts, datasets and resources separately. Submission receipts are local to one profile. Preserve them across restarts.
- No background auto-login, auto-submission, forced shutdown, volume deletion, host firewall edits or system proxy installation.
- The optional macOS `login.command` helper requires an interactive terminal. It displays the VNC credential locally, waits up to 90 seconds for Return, and opens the system Screen Sharing client with a verified loopback address. The credential is kept out of process arguments and the clipboard. Erasing the line cannot erase screenshots or terminal recordings. The existing VNC credential remains valid after the line is hidden.

## Optional browser for web authentication

Only use `browser.command` if your institution permits this login method. Enter the official VPN hostname, keep certificate checks enabled and stop on unfamiliar redirects or installation prompts. Never paste a sign-in URL with a token into a command. The helper has no facility to enter passwords or approve MFA. Do not use the temporary browser for general browsing.

The optional `--jobs` mode opens HTTPS on the configured cluster IP. This IP may remain in Docker metadata. It checks the tunnel route at launch. The browser is not bound to a specific interface and a later route change could redirect traffic. Close the browser before disconnecting aTrust. The page can have controls to modify jobs. Viewing it does not make those controls read-only.

- The [Docker network namespace](https://docs.docker.com/engine/network/#container-networks) is shared with the managed VPN container. This gives Firefox a path to its loopback login service, including when a native client already uses the same port on the host. The browser can also reach other destinations available to the VPN container. The CLI's single SSH target restriction applies to the SSH path.
- The browser runs unprivileged with a read-only root filesystem, no added devices, no bind mounts, all Linux capabilities dropped and a separate temporary profile. A pinned Debian base is used with signed distribution packages fetched at build time. The image cache and stopped container metadata, including the VPN homepage domain, can remain in Docker. Temporary profile data disappears when the browser container stops. Protect local Docker access.
- The browser's own VNC server uses a private Unix socket inside that container. The foreground helper listens on a dynamically allocated IPv4 loopback port, forwarding only to that one display through Docker. The browser display has its own random credential, a timeout, and clipboard synchronization disabled. Local users may still reach the host port. Never expose or forward it.
- Typing `q` and pressing Enter in the terminal requests a graceful stop of the temporary browser by full ID and ownership label. The VPN gateway is left running. An unexpected terminal exit may leave the browser running until its timeout. Verify browser termination before leaving the machine. The tool never changes the host's web login port, TLS trust store or browser profiles.

## Optional macOS jobs panel

The desktop app uses a nonpersistent WebKit data store. It sets a per-store HTTP CONNECT proxy with failover disabled before requesting the configured HTTPS origin. The URL and TLS validation remain with WebKit. The app does not install a certificate or change the system proxy. An authenticated portal can still change jobs. This is a browser view, not a read-only API.

The helper listens only on an ephemeral IPv4 loopback port while its parent keeps the pipe open. It accepts authenticated CONNECT requests for the configured IPv4 address on port 443 only. The random session credential goes through an anonymous pipe. The helper consumes the CONNECT headers locally and relays the encrypted stream through a Docker exec process. The full container ID is fixed at startup. Each stream checks the route and binds socat to the configured interface. The destination restriction is by host and port, not by HTTPS path.

The panel checks the saved host network baseline at startup. When a user explicitly recognizes a change, the panel can instead compare against a fresh snapshot kept only in memory. This cannot attest to network state before that point. Baseline files and SSH checks are unchanged. The panel compares the selected snapshot again every 30 seconds. A periodic check cannot prevent changes between observations. A new connection, missing route, blocked proxy or expired login can interrupt the website. A single-origin proxy is not a general browser sandbox. Do not use the panel on an untrusted computer.

## Reporting

Use GitHub private vulnerability reporting if enabled, or contact the maintainer via the public profile. Never include login credentials, internal addresses, private job logs, session screenshots or unredacted profiles in public reports.

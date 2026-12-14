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

## Reporting

Use GitHub private vulnerability reporting if enabled, or contact the maintainer via the public profile. Never include login credentials, internal addresses, private job logs, session screenshots or unredacted profiles in public reports.

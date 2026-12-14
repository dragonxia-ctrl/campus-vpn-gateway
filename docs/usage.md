# Operator guide

## One profile, one destination

Start with `cvg doctor` without a profile. It only inspects Docker metadata on the active local Unix socket. An inaccessible engine produces a nonzero exit and no assessment of image availability. A negative tag check is informational because custom builds are supported. Add `--from-ssh ALIAS` to check the first identity's file permissions and look up the numeric address in the user's known hosts file. Only use trusted SSH configuration, as OpenSSH may evaluate local configuration directives during import. The diagnostic never prints those values and does not authenticate the server.

The default profile directory is `~/.config/campus-vpn-gateway`. Select another private directory using `cvg --home PATH COMMAND`. Keep it outside every Git checkout. Directories must be owned by the current user with mode 0700. Credentials, scripts, input files and state must be regular owner-only files, normally mode 0600. The tool never changes permissions on your existing SSH key.

The generated `config.json` stores a numeric IPv4 host, username, path to a private key, full local Docker image ID, tunnel interface, optional web callback and two SHA-256 allowlists. Read and verify the file before using it. Reinitialize in a new profile when changing targets, image or callback settings. Keep a single active profile if a web login needs the fixed callback port.

**Image contract.** Use a reviewed aTrust GUI build with `/bin/sh`, `start.sh`, VNC on 5901, `ip`, and `socat` with Linux SO_BINDTODEVICE support. See the [upstream usage guide](https://github.com/docker-easyconnect/docker-easyconnect/blob/master/doc/usage.md). A local Docker Engine using a Unix socket, Linux containers, a TUN device and a compatible network policy are required. Clear Docker endpoint overrides before launching. No remote Docker engine is supported.

On Linux ARM64 engines, `cvg image` looks up a fixed [community image manifest](https://hub.docker.com/layers/hagb/docker-atrust/latest/images/sha256-60a9114dc31a10b9a809ceb283697748fe325143c78689fc9300522f89af6875). Only `cvg image --pull` may download it and only when Docker reports it missing. The command never starts a container. Review the source and version first. `cvg init --from-ssh ALIAS --arm64` resolves that exact local manifest to the Docker image ID. A registry manifest digest and a local image ID can differ. Neither the controller nor API performs automatic updates.

**SSH contract.** Use an existing, trusted port 22 profile with the server key enrolled for its numeric address. The live session uses a fresh OpenSSH configuration and does not inherit jump hosts, multiplexing sockets or forwarding rules. Encrypted keys can be unlocked locally using an agent. Agent forwarding is disabled. The profile directory stays locked during a CLI shell, so another process cannot stop that session through this tool.

## When the browser must run inside the VPN network

Use the project checkout on macOS with an installed `.venv`, a host baseline and the gateway already running. Run `./browser.command vpn.example.edu` with only your institution's verified hostname. It builds an isolated Firefox image locally, using the `browser/` build context. The first prompt waits until you are ready. Press Return to start the browser, note its new display password, then press Return again to open Screen Sharing. Enter the new password there. Keep the terminal open during authentication. After confirming login in the VPN desktop, type `q` and press Return in the terminal to end the browser session. A blank line does not close the session or extend its deadline. The temporary browser is independent of the VPN container's lifecycle. Keep the display and terminal private throughout. See the [security model](../SECURITY.md#optional-browser-for-web-authentication).

The helper checks `initial` by default. Investigate unexpected network changes before proceeding. If you changed networks intentionally, verify connectivity while the container VPN is still signed out. To measure only the subsequent login, capture `cvg baseline --name before-login` once. Add `--baseline before-login` to the browser command and use `cvg verify --name before-login --health` afterward. The helper checks this same snapshot before building, before launching and on normal exit. It never creates a baseline or falls back to another name.

This workflow uses the VPN container's network namespace and needs no host web callback mapping. Leave `--web-callback` off when a native client occupies the port. Do not stop system services to free the port. No changes to host browser defaults or Mac sharing settings are needed.

On ARM64, the builder loads the [pinned Debian filesystem](https://github.com/docker-library/repo-info/blob/master/repos/debian/remote/bookworm-slim.md) into the local build context, so BuildKit does not need to resolve a multi-platform registry index. If the registry pull fails, it retrieves the same compressed layer from the [official image source](https://github.com/debuerreotype/docker-debian-artifacts/tree/657d5664bd8e7d6833fa48225b8110774cc17666/bookworm/slim/oci/blobs) over HTTPS. Interrupted downloads there can resume next time. Only the public base layer is cached, under the user's cache directory in `campus-vpn-gateway`. The builder checks the archived layer SHA-256 and the uncompressed filesystem SHA-256 before use. The base layer is never unpacked to the host filesystem. Keep TLS and digest verification enabled. Firefox and supporting packages still need access to the signed Debian package repositories.

The optional desktop image requires BuildKit. It uses locked build caches for Debian package lists and archives. They contain package data only. Docker controls their retention. Initial downloads can take time. The interactive build runs until Docker finishes or you interrupt it. The browser's separate 15-minute session limit begins when the desktop starts.

For slow downloads, `./browser.command vpn.example.edu --tuna` adds the [Tsinghua University mirror](https://www.debian.org/mirror/list) during the build. It receives package requests. The portal hostname is only used at runtime. Debian's original sources remain enabled, including security updates. APT checks [signed metadata and package checksums](https://manpages.debian.org/bookworm/apt/apt-secure.8.en.html). If the combined index update fails, the builder retries with just Debian's original sources. Omit the flag to use the original sources on a subsequent build.

### Cluster jobs page

After signing in to aTrust, run `./browser.command --jobs` to open HTTPS at the configured cluster IPv4 address on the fixed path `/jobs`. The helper accepts the same mirror and baseline options as the login browser. It checks the target route before launch. It does not open SSH, publish a proxy, copy cookies, or set a host browser preference. Verify that your institution provides this page at that IP and port 443. Stop on certificate errors and request the supported address from the administrator. Use `cvg jobs` for a read-only Slurm queue query over SSH.

## Local HTTP API

Run `cvg serve` in the foreground. Its socket is `gateway.sock` under the profile. The bearer token is generated on startup and stored in `api.json`. The token changes on restart. The API never returns it. For example, from a second terminal, use the following client for the default profile. It places no secret in process arguments.

```python
import http.client
import json
import socket
from pathlib import Path

profile = Path.home() / ".config/campus-vpn-gateway"
auth = json.loads((profile / "api.json").read_text())
conn = http.client.HTTPConnection("localhost")
conn.sock = socket.socket(socket.AF_UNIX)
conn.sock.settimeout(60)
conn.sock.connect(str(profile / "gateway.sock"))
conn.request("GET", "/vpn/status", headers={"Authorization": "Bearer " + auth["token"]})
response = conn.getresponse()
print(response.status, response.read().decode())
conn.close()
```

Requests use exact paths without request bodies, browser origins or query strings. A single foreground process serializes operations. Stop it with Ctrl-C. If the socket path exists after an abnormal exit, first verify no server is using it. The program refuses to replace existing sockets.

| Operation | Path | CLI | Required server mode |
|---|---|---|---|
| GET | `/vpn/status` | `status` | default |
| GET | `/vpn/login` | `login` | default |
| GET | `/vpn/health` or `/cluster/status` | `health` | default |
| GET | `/cluster/resources` | `resources` | default |
| GET | `/cluster/jobs` | `jobs` | default |
| GET | `/cluster/jobs/{number}` | `progress NUMBER` | default |
| GET | `/cluster/jobs/{number}/logs` | `logs NUMBER` | default |
| GET | `/cluster/jobs/{number}/results` | `results NUMBER` | default |
| POST | `/vpn/start`, `/vpn/stop` | `start`, `stop --confirm` | `--manage` |
| POST | `/experiments/sync/{name}` | `sync NAME --confirm` | `--allow-submit` |
| POST | `/cluster/jobs/{name}` | `submit NAME --id REQUEST --confirm` | `--allow-submit` |

The job submission API requires an `Idempotency-Key` header with 8–64 letters, digits, underscores or hyphens. Status 401 means missing or wrong token, 403 means a disabled operation, 409 means a local guard or command rejected the request, and 503 indicates unavailable state. Neither a failed request nor a timeout authorizes a new submission.

## Approved experiments

Leave `templates` and `inputs` empty for read-only use. Read-only administrators can query the current user's queue. Enabling submission is optional and can consume billable resources. Follow the cluster's scheduling rules.

1. Review a local Slurm script, including resource limits, referenced programs and output handling. Store it as `NAME.sbatch` inside the private profile. Use short lowercase names made of letters, digits, underscores and hyphens, starting with a letter. Maximum size is 64 KiB.
2. Compute its SHA-256 locally, for example with `shasum -a 256 NAME.sbatch`. Map its name to that 64-character lowercase digest in the profile's `templates`. Restart the server after changing the profile. The script is submitted on standard input, with no request-supplied parameters.
3. Optional input staging accepts one approved file per command. Map a private `NAME.input` of at most 16 MiB to its SHA-256 in `inputs`. Sync creates a new `cvg-input-DIGEST/data` under the SSH login directory, checks the remote hash, and refuses to replace a pre-existing directory. A partial transfer needs manual inspection. There is no directory mirroring or automatic cleanup.
4. Job logs go to `cvg-JOBID.out` in the SSH login directory. For results, have the job write `cvg-JOBID.json` there, using `SLURM_JOB_ID`. Progress needs Slurm accounting. The gateway returns the last 16 KiB of a log or up to 64 KiB of JSON for jobs recorded locally. Keep all secrets out of outputs.

**Retries.** A request is reserved before the SSH submission. If the reply is lost, query the scheduler and check your records manually. Reusing the ID cannot resend it. A different ID, a different profile, state loss or a reset can lead to a second job. Never infer completion from an empty queue. The tool does not cancel jobs.

## Acceptance and recovery

On macOS, `cvg baseline` records salted hashes under the private profile, without retaining raw routes, resolvers or proxy addresses. Capture this before the first gateway start while the usual host VPN is in the desired state. `cvg start --baseline initial` checks before and after starting. `cvg verify` compares locally without starting Docker or contacting the cluster. After login, `cvg verify --health` compares before and after one read-only SSH and Slurm check. If a required observation is missing or different beforehand, the guarded operation is skipped. If it changes during execution, the command reports failure and the previous action may already have completed. Inspect `cvg status` before retrying. No automatic stop or route repair occurs.

The comparison includes IPv4 and IPv6 route rows excluding neighbor and protocol-cloned entries, plus the DNS and proxy configuration reported by macOS. Transient changes between samples and individual application behavior require separate observation. Check external services and your existing session independently. Changes can also have unrelated causes. The initial baseline cannot be overwritten. For another run use `cvg baseline --name second`, `cvg start --baseline second` and `cvg verify --name second --health`. Never capture a replacement while diagnosing unexplained changes. Unguarded CLI and API operations do not consult these optional baselines.

- First verify a permitted campus connection independently. Record whether the cluster is reachable without a second VPN, and whether the usual external services work without the campus client.
- With only the usual host network active, start the isolated client. Complete normal authentication. Check the host routing and DNS before and after, then check `cvg health` and external service availability. Do not run both native and container campus clients simultaneously.
- Confirm an approved test session can stop without changing the host's proxy or VPN. A missing tunnel must produce an error. Do not replace the expected tunnel with an ordinary network interface.
- If creation is interrupted, retain `state.json`. Inspect only the generated resources and compare full IDs with the `io.github.dragonxia-ctrl.campus-vpn-gateway` label. The tool will not adopt a same-name container. After an uncertain operation, inspect status before retrying. An unresponsive container will not be forcibly killed.
- VNC connection refused immediately after startup can mean that the GUI is still initializing. If the callback port conflicts, do not stop another application's service. If the required official login or checks are unsupported, stop and consult the campus administrator.

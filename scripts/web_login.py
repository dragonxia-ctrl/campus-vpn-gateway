"""A temporary, isolated browser sharing only the managed gateway's network namespace."""
import argparse
import gzip
import hashlib
import html
import json
import os
import re
import secrets
import select
import shutil
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from campus_vpn_gateway.cli import DEFAULT
from campus_vpn_gateway.config import Refused, Store, private, require, valid_name
from campus_vpn_gateway.container import ID, PROXY_KEYS, Container
from campus_vpn_gateway.network import verify

ROOT = Path(__file__).resolve().parents[1]
LABEL = "io.github.dragonxia-ctrl.campus-vpn-gateway.browser"
DEBIAN_ARM = "debian@sha256:2c7d65beae867ab7d97e2dac88cd42dc17224fe1bc8e763c350bc2ce34962a1f"
LAYER = "7f1aa0b5c351d0542b2066749ed47608e5873bcdd1fd14f4df6f0a05cac02f8e"
DIFF_ID = "dffde27e47b1a49c13d02cea2eb7f917ba25136c4d2f25dd4c09c0f74e182322"
SOURCE = ("https://raw.githubusercontent.com/debuerreotype/docker-debian-artifacts/"
          "657d5664bd8e7d6833fa48225b8110774cc17666/bookworm/slim/oci/blobs/rootfs.tar.gz")
LAYER_BYTES = 28144305


def layer_cache():
    root = "Library/Caches" if sys.platform == "darwin" else ".cache"
    return Store(Path.home() / root / "campus-vpn-gateway")


def portal(host):
    labels = host.split(".")
    require(len(host) <= 253 and len(labels) >= 2 and labels[-1].isalpha() and all(
        re.fullmatch("[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
        for part in labels), "只填学校官方 VPN 域名，不要填完整网址、端口或认证链接。")
    return "https://" + host.lower() + "/"


def materialize(source, target):
    """Write a single verified tar file. Never extract image paths on the host."""
    sha = hashlib.sha256()
    size = 0
    with target.open("xb") as dest:
        while data := source.read(1024 * 1024):
            size += len(data)
            require(size <= 128 * 1024 * 1024, "Unexpected Debian layer size")
            sha.update(data)
            dest.write(data)
    require(sha.hexdigest() == DIFF_ID, "Debian filesystem digest mismatch. Build stopped")


def from_official_archive(target):
    cache = layer_cache()
    archive = cache.root / (LAYER + ".gz")
    part = cache.root / (LAYER + ".part")
    with cache.lock():
        if not os.path.lexists(archive):
            if not os.path.lexists(part):
                cache.create(part.name, b"")
            private(part)
            if part.stat().st_size < LAYER_BYTES:
                print("正在获取基础文件，支持断点续传…", file=sys.stderr, flush=True)
                subprocess.run(["/usr/bin/curl", "-q", "--proto", "=https", "--fail",
                                "--show-error", "--progress-bar", "--connect-timeout", "25",
                                "--max-time", "1500", "--continue-at", "-", "--max-filesize",
                                str(LAYER_BYTES), "--output", str(part), SOURCE], check=True,
                               timeout=1520)
            if part.stat().st_size != LAYER_BYTES or hashlib.sha256(part.read_bytes()).hexdigest() != LAYER:
                part.rename(cache.root / ("rejected-" + secrets.token_hex(8)))
                raise Refused("Compressed Debian layer digest mismatch. Build stopped")
            part.rename(archive)
        private(archive)
        require(archive.stat().st_size == LAYER_BYTES
                and hashlib.sha256(archive.read_bytes()).hexdigest() == LAYER,
                "Cached Debian layer digest mismatch. Build stopped")
        with gzip.open(archive, "rb") as stream:
            materialize(stream, target)


def arm_context(docker, tmp):
    context = tmp / "input"
    context.mkdir()
    target = tmp / "rootfs.tar"
    bundle = tmp / "base.tar"
    cache = layer_cache().root
    if any(os.path.lexists(cache / (LAYER + ext)) for ext in (".gz", ".part")):
        from_official_archive(target)
    elif subprocess.run([*docker, "image", "inspect", DEBIAN_ARM], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=20).returncode:
        print("正在按固定摘要准备 Debian ARM64 基础镜像…", file=sys.stderr, flush=True)
        try:
            subprocess.run([*docker, "image", "pull", "--platform=linux/arm64", DEBIAN_ARM],
                           check=True, stdout=sys.stderr, timeout=180)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            print("仓库下载失败，正在从 Debian 官方镜像构建仓库核对同一文件…", file=sys.stderr, flush=True)
            from_official_archive(target)
    if not target.exists():
        subprocess.run([*docker, "image", "save", "--output", str(bundle), DEBIAN_ARM],
                       check=True, timeout=120)
        with tarfile.open(bundle) as archive:
            index = json.load(archive.extractfile("manifest.json"))
            require(len(index) == 1 and len(index[0]["Layers"]) == 1, "Unexpected image layout")
            entry = archive.getmember(index[0]["Layers"][0])
            require(entry.isfile(), "Unexpected image layer")
            with archive.extractfile(entry) as stream:
                if stream.read(2) == b"\x1f\x8b":
                    stream.seek(0)
                    with gzip.GzipFile(fileobj=stream) as decoded:
                        materialize(decoded, target)
                else:
                    stream.seek(0)
                    materialize(stream, target)
    target.rename(context / "rootfs.tar")
    shutil.copyfile(ROOT / "browser/desktop.sh", context / "desktop.sh")
    _, rest = (ROOT / "browser/Dockerfile").read_text().split("\n", 1)
    (context / "Dockerfile").write_text("FROM scratch\nADD rootfs.tar /\n" + rest)
    print("Debian ARM64 文件校验通过。", file=sys.stderr, flush=True)
    return context


class BrowserParser(argparse.ArgumentParser):
    def error(self, message):
        # A pasted login URL can contain sensitive query parameters.
        raise Refused("用法：browser.command (学校VPN域名 [--cas] | --jobs) [--tuna] [--baseline 名称]")


def browser_options(args):
    parser = BrowserParser(prog="browser.command", allow_abbrev=False)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("host", nargs="?")
    target.add_argument("--jobs", action="store_true", help="Open the configured cluster's HTTPS /jobs page")
    parser.add_argument("--cas", action="count", default=0, help="Open the client-provided CAS login form")
    parser.add_argument("--tuna", action="count", default=0, help="Add the TUNA Debian mirror")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--baseline", action="append", help="Existing macOS network baseline")
    network.add_argument("--review-baselines", action="append",
                         help="Check one or two saved profiles and ask about network changes")
    options = parser.parse_args(args)
    names = options.review_baselines or options.baseline or ["initial"]
    require(options.tuna <= 1 and len(names) == 1, "请勿重复选项。")
    baseline = names[0]
    if options.review_baselines:
        baseline = tuple(baseline.split(","))
        require(1 <= len(baseline) <= 2 and all(map(valid_name, baseline)),
                "请指定一个或两个有效的网络记录名称。")
    else:
        require(valid_name(baseline), "请使用单个有效的网络基线名称。")
    url = None if options.jobs else portal(options.host)
    if options.cas:
        require(options.cas == 1 and not options.jobs and options.host.lower().startswith("vpn."),
                "统一认证只支持形如 vpn.example.edu 的学校域名。")
        portal(options.host.lower()[4:])
        url += "passport/v1/public/casLogin?"
    return url, bool(options.tuna), baseline


def confirm_network(changes):
    labels = {"inet": "IPv4 路由", "inet6": "IPv6 路由", "dns": "DNS", "proxy": "系统代理"}
    print("网络变化涉及" + "、".join(labels[key] for key in changes) + "。")
    print("仅当你确认切换过 Wi-Fi 或外层 VPN、外网正常且变化符合预期时，才继续。")
    print("仅本次使用当前网络，原记录保持不变。无法核对本次确认之前的变化。")
    print("输入 1 并按回车继续，直接按回车取消。", flush=True)
    require(sys.stdin.readline() == "1\n", "已取消，未启动浏览器，未改动网络记录。")
    return True


def browser_guard(store, baseline):
    if isinstance(baseline, str):
        # Plain --baseline stays strict. Only the interactive review mode may ask.
        verify(store, baseline)
        return lambda: verify(store, baseline)
    if __package__:
        from .panel_bridge import session_guard
    else:
        # python -I excludes the checkout. Import only from this script's directory.
        sys.path.insert(0, str(ROOT / "scripts"))
        from panel_bridge import session_guard
    try:
        guard = session_guard(store, ",".join(baseline), confirm_network)
    except Refused as exc:
        if str(exc).startswith("已取消"):
            raise
        if str(exc).startswith("Host network changed"):
            raise Refused("确认期间 Mac 网络再次变化。请等网络稳定后重新打开。") from None
        if str(exc).startswith("Host baseline missing"):
            raise Refused("找不到已保存的网络记录，请检查面板安装时选择的记录名称。") from None
        raise Refused("无法读取或核对 Mac 网络设置与已有记录。已停止，未改动网络记录。") from None

    def recheck():
        try:
            guard()
        except Refused as exc:
            if str(exc).startswith("Host network changed"):
                raise Refused("本次会话中 Mac 网络发生变化，请核对网络后重新打开。") from None
            raise Refused("无法继续核对 Mac 网络，已停止本次浏览器会话。") from None

    return recheck


def client_login(gateway, vpn_id, prefix):
    # The community image's URLWIN helper displays and records the same URL.
    # Only look at the most recent entry. Never log it or pass it as an argument.
    script = "tail -n 1 /root/open-urls | head -c 8193"
    link = gateway.docker("exec", vpn_id, "sh", "-c", script)
    require(link.startswith(prefix) and len(prefix) < len(link) <= 8192
            and re.fullmatch(r"[!-~]+", link) and not any(c in link for c in '<>"\\#'),
            "未找到本次学校统一认证地址。请先在 aTrust 点 Log In，保留提示窗口。")
    return link


def login_page(link):
    """Only offer a locale choice for the exact unsigned two-field form."""
    escaped = html.escape(link, quote=True)
    head = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="referrer" content="no-referrer">')
    match = re.fullmatch(r"https://vpn\.([a-z0-9.-]+)/passport/v1/public/casLogin"
                         r"\?lang=&sfDomain=\1", link)
    if not match:
        return (head + '<meta http-equiv="refresh" content="0;url=' + escaped + '">').encode()
    home = portal("vpn." + match[1])
    chinese = escaped.replace("?lang=&amp;", "?lang=zh-CN&amp;", 1)
    english = escaped.replace("?lang=&amp;", "?lang=en-US&amp;", 1)
    return (head + f"""
<title>校园 VPN · 选择登录入口</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>
* {{ box-sizing:border-box }}
body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#eef3f7;
       font:16px/1.7 sans-serif; color:#152f44 }}
main {{ width:min(570px,92vw); background:white; padding:38px 42px; border-radius:19px;
       box-shadow:0 12px 42px #214b6513; border:1px solid #dce6ed }}
small {{ color:#047466; font-weight:bold; letter-spacing:.05em }}
h1 {{ font-size:28px; margin:12px 0 4px }}
p {{ color:#4b6375; margin:0 0 22px }}
a {{ display:block; text-decoration:none; color:#164561; font-size:16px; font-weight:bold;
    border:1px solid #cbdae5; padding:12px; text-align:center; border-radius:9px }}
.primary {{ background:#006c60; color:white; border-color:#006c60 }}
a:hover {{ filter:brightness(.92); box-shadow:0 2px 9px #12344318 }}
nav {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:12px }}
footer {{ margin-top:24px; font-size:14px; color:#486477 }}
footer a {{ display:inline; padding:0; font-size:14px; text-decoration:underline; border:none }}
</style>
<main>
<small>校园 VPN　/　{home[8:-1]}</small>
<h1>选择登录入口</h1>
<p>客户端没有指定语言。选择中文会填入 zh-CN，随后进入学校认证流程。</p>
<a class="primary" href="{chinese}">中文登录　→</a>
<nav><a href="{home}">学校 VPN 首页</a><a href="{english}">English</a></nav>
<footer>如果提示参数错误，可按左上角 ← 返回，换用学校首页或
<a href="{escaped}">原始请求</a>。请在确认学校域名后扫码。</footer>
</main></html>""").encode("utf-8")


def deliver_login(docker, cid, link):
    # Put the hand-off into the new browser's tmpfs via stdin, outside Docker
    # command metadata. The page is local, has no script and sends no referrer.
    page = login_page(link)
    script = ('set -eu; umask 077; mkdir -p "$HOME"; cat > "$HOME/auth.new"; '
              'mv "$HOME/auth.new" "$HOME/auth.html"')
    proc = subprocess.run([*docker, "exec", "-i", cid, "sh", "-c", script],
                          input=page, capture_output=True, timeout=10)
    require(proc.returncode == 0, "无法将登录请求交给临时浏览器。")


def jobs_page(gateway, vpn_id):
    # Reuse the SSH gateway's ownership and route guard, without opening SSH.
    require(gateway.active()["Id"] == vpn_id, "Gateway changed before opening jobs")
    gateway.proxy()
    return f"https://{gateway.cfg.host}/jobs"


def build(docker, *, tuna=False):
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "browser.id"
        arch = subprocess.check_output([*docker, "version", "--format", "{{.Server.Arch}}"],
                                       text=True, timeout=12).strip()
        context = arm_context(docker, Path(tmp)) if arch in {"arm64", "aarch64"} else ROOT / "browser"
        # Allow slow package downloads. Operators can interrupt with Ctrl-C.
        options = ["--build-arg", "CVG_APT_SOURCE=tuna"] if tuna else []
        subprocess.run([*docker, "build", *options, "--iidfile", str(file), str(context)],
                       check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        image = file.read_text().strip()
    require(re.fullmatch("sha256:[a-f0-9]{64}", image), "Browser build failed")
    return image


def launch(docker, image, vpn_id, url):
    require(ID.fullmatch(vpn_id), "Invalid gateway ID")
    owner = secrets.token_hex(16)
    flags = ["--label", LABEL + "=" + owner, "--read-only", "--user=10001:10001",
             "--cap-drop=ALL", "--security-opt=no-new-privileges", "--init", "--restart=no",
             "--network=container:" + vpn_id, "--log-driver=none", "--pids-limit=384",
             "--memory=1536m", "--cpus=2", "--shm-size=256m",
             "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=512m,mode=1777"]
    for key in PROXY_KEYS:
        flags.extend(["--env", key + "=", "--env", key.lower() + "="])
    args = [*docker, "run", "-d", "--pull=never", *flags, image, url]
    cid = subprocess.check_output(args, text=True, timeout=35, stdin=subprocess.DEVNULL).strip()
    require(ID.fullmatch(cid), "Cannot identify browser")
    return cid, owner


def display_code(docker, cid):
    for _ in range(40):
        result = subprocess.run([*docker, "exec", cid, "sh", "-c",
                                 'test -e "$HOME/ready" && cat "$HOME/code"'],
                                capture_output=True, timeout=5)
        if result.returncode == 0:
            code = result.stdout.decode("ascii")
            require(re.fullmatch("[a-zA-Z0-9]{8}", code), "Invalid temporary code")
            return code
        if b"not running" in result.stderr:
            break
        time.sleep(.5)
    raise Refused("临时浏览器未就绪。原有 VPN 不受此操作控制。")


def stop_browser(docker, cid, owner):
    raw = subprocess.check_output([*docker, "inspect", "--type", "container", cid], timeout=10)
    info = json.loads(raw)[0]
    require(info["Id"] == cid and info["Config"]["Labels"].get(LABEL) == owner,
            "Browser ownership mismatch")
    if info["State"]["Running"]:
        subprocess.run([*docker, "stop", "--time=-1", cid], timeout=25, check=True,
                       stdout=subprocess.DEVNULL)


class DisplayServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, docker, cid):
        self.command = [*docker, "exec", "-i", cid, "socat", "STDIO",
                        "UNIX-CONNECT:/tmp/browser/display.sock"]
        self.limit = threading.BoundedSemaphore(4)
        super().__init__(("127.0.0.1", 0), DisplayHandler)


class DisplayHandler(socketserver.BaseRequestHandler):
    def handle(self):
        if self.client_address[0] != "127.0.0.1" or not self.server.limit.acquire(False):
            return
        try:
            subprocess.run(self.server.command, stdin=self.request, stdout=self.request,
                           stderr=subprocess.DEVNULL, timeout=920)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            self.server.limit.release()


def wait_for_close(deadline, guard=None):
    print("请保持终端打开。使用完毕后，在这里输入 q 并按回车关闭临时浏览器。",
          flush=True)
    while (remaining := deadline - time.monotonic()) > 0:
        interval = min(remaining, 30) if guard else remaining
        if not select.select([sys.stdin], [], [], interval)[0]:
            if interval == remaining:
                break
            guard()
            continue
        if guard:
            guard()
        line = sys.stdin.readline()
        if not line or line.strip().lower() == "q":
            return
        print("浏览器仍在运行。关闭时请输入 q 并按回车。", flush=True)
    print("临时浏览器会话已到时。", flush=True)


def main():
    require(sys.platform == "darwin" and sys.stdin.isatty() and sys.stdout.isatty()
            and sys.stderr.isatty(), "请在 Mac 本机终端运行。")
    url, tuna, baseline = browser_options(sys.argv[1:])
    store = Store(DEFAULT)
    gateway = Container(store, store.config())
    guard = browser_guard(store, baseline)
    vpn_id = gateway.active()["Id"]
    docker = ["docker", "--host", gateway.endpoint]
    print("正在准备独立 Firefox。首次构建需要下载 Debian 软件包，请稍候。", flush=True)
    image = build(docker, tuna=tuna)
    print("\aFirefox 已准备好。按回车启动并生成 8 位桌面密码。", flush=True)
    require(sys.stdin.readline() == "\n", "已取消打开临时浏览器。")
    with store.lock():
        guard()
        require(gateway.active()["Id"] == vpn_id and gateway.endpoint == docker[2],
                "Gateway changed during browser build")
        jobs = url is None
        link = None
        if jobs:
            url = jobs_page(gateway, vpn_id)
        elif url.endswith("/casLogin?"):
            link = client_login(gateway, vpn_id, url)
            url = "client-login"
        cid, owner = launch(docker, image, vpn_id, url)
    try:
        guard()
        if link:
            deliver_login(docker, cid, link)
            link = None
        deadline = time.monotonic() + 900
        code = display_code(docker, cid)
        with DisplayServer(docker, cid) as server:
            port = server.server_address[1]
            if jobs:
                print("已请求在隔离浏览器打开集群 /jobs。若遇证书警告，请停止并向管理员核对。")
            else:
                print("这是新的浏览器桌面。请在里面完成学校登录，切勿把验证码发给别人。")
            # Load the sibling display helper only from this checkout.
            sys.path.insert(0, os.fspath(ROOT / "scripts"))
            from mac_login import reveal
            reveal(code)
            guard()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                subprocess.run(["/usr/bin/open", "-b", "com.apple.ScreenSharing",
                                f"vnc://127.0.0.1:{port}"], timeout=10, check=True,
                               stdin=subprocess.DEVNULL)
                wait_for_close(deadline, guard)
            finally:
                server.shutdown()
    finally:
        stop_browser(docker, cid, owner)
    guard()
    print("临时浏览器已关闭，Mac 网络设置与本次会话开始时一致。")


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(str(exc))
    except (KeyboardInterrupt, OSError, KeyError, ValueError, subprocess.SubprocessError):
        sys.exit("浏览器操作未完成，请检查终端中的提示。未请求停止 VPN。")

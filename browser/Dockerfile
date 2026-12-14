FROM debian:bookworm-slim@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e
ARG CVG_APT_SOURCE=debian
RUN --mount=type=cache,target=/var/cache/cvg-apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    set -eu; \
    extra=/etc/apt/sources.list.d/00-cvg.sources; \
    case "$CVG_APT_SOURCE" in \
        debian) ;; \
        tuna) sed 's|^URIs: http://deb.debian.org/|URIs: http://mirrors.tuna.tsinghua.edu.cn/|' \
            /etc/apt/sources.list.d/debian.sources > "$extra" ;; \
        *) exit 2 ;; \
    esac; \
    if ! apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=2 update; then \
        test "$CVG_APT_SOURCE" = tuna; \
        rm "$extra"; \
        apt-get -o APT::Update::Error-Mode=any -o Acquire::Retries=3 update; \
    fi; \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 \
    -o Dir::Cache::archives=/var/cache/cvg-apt install -y --no-install-recommends \
    ca-certificates dbus-x11 firefox-esr fonts-wqy-zenhei openbox socat \
    tigervnc-standalone-server tigervnc-tools xauth x11-utils \
    && rm -f "$extra" \
    && useradd --uid 10001 --home-dir /tmp/browser --no-create-home browser
COPY --chmod=755 desktop.sh /usr/local/bin/desktop
ENV HOME=/tmp/browser DISPLAY=:71 LANG=C.UTF-8 XAUTHORITY=/tmp/browser/.Xauthority
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/desktop"]

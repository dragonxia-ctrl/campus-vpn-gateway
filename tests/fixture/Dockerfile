FROM alpine:3.22
RUN apk add --no-cache iproute2 socat py3-paramiko
COPY --chmod=755 start.sh /usr/local/bin/start.sh
COPY peer.py /peer.py

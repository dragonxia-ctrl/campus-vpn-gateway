#!/bin/sh
set -eu
test "${#PASSWORD}" -eq 8
# In this CI-only network namespace, a dummy link absorbs all packets.
ip link add tun42 type dummy
ip link set tun42 up
ip route add 192.0.2.7/32 dev tun42
trap 'exit 0' TERM
while :; do sleep 1; done

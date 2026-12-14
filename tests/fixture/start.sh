#!/bin/sh
set -eu
test "${#PASSWORD}" -eq 8
trap 'exit 0' TERM
while :; do sleep 1; done

#!/bin/bash
# Persistent local forward for the Xinglian board snapshot fetch:
# cloud 127.0.0.1:18766 -> host-b 127.0.0.1:18765 (xinglian station
# container, loopback-bound on host-b). Verified 2026-12-26: station runs
# on host-b Docker, so this skips the host-a ProxyJump hop entirely.
# SSH -C compression matters: /tasks is ~2.7MB uncompressed JSON (467
# tasks with full instruction/context/result; station has no gzip and
# no limit param); compression cut transfer ~16.8s -> ~6.5s.
# fetch_snapshot.py probes this port first and falls back to its cold
# host-a tunnel when the probe fails.
exec ssh -C -F /home/<YOUR_USER>/workspace/tools/ssh_config_muse \
  -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=15 \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -o TCPKeepAlive=yes \
  -N -L 127.0.0.1:18766:127.0.0.1:18765 host-b

# CHECKS: this repo's timers and what a red one means

Each row is a systemd timer that runs code from this repo on a fleet host: what it does, how often, what red means, and where to look. This repo is public, so the host column names a **role**, never a host name (row 7957ed97).

| timer | host | unit kind | cadence | does | red means | where to look |
|---|---|---|---|---|---|---|
| mempalace-outline-sync.timer | a desktop on the private network (the wiki is reachable only there; hosted CI runners can never reach it) | user | daily 03:17 | `scripts/sync-outline.py` (one-way: this repo's docs to the team wiki), run from the checkout's `.venv` with its token from a local env file (`~/.config/mempalace/outline-sync.env`, not in this repo) | `Result=failed`: the wiki API refused or timed out, or the env file is missing. The wiki keeps its last good copy | `systemctl --user show mempalace-outline-sync.service -p Result -p ExecMainStatus`, then its journal |
| familiar-disk-monitor.timer | the palace host (the database's docker volume) | system | every 15 min | `scripts/ops/familiar-disk-monitor.sh`: usage of the filesystem holding `/var/lib/docker`; silent below 85% | a JSON `WARN` line at ≥ 85%; at ≥ 90% also a page (critical at ≥ 95%). A failed unit means the script could not measure | `journalctl -u familiar-disk-monitor`; installed by `scripts/ops/install-familiar-disk-monitor.sh` |

A timer added to this repo gets a row here in the same PR.

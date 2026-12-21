# Network Health Subsystems Reference

## Subsystems

`unifi_get_network_health` returns one object per subsystem. Fields the controller does not report are left out.

| Subsystem | Key Fields | What It Tells You |
|-----------|-----------|-------------------|
| `wan` | `status`, `num_gw`, `wan_ip`, `isp_name`, `gateways`, `uptime_stats` | Gateway and WAN link health; `uptime_stats` holds each WAN's connectivity-monitor availability and average latency, the closest thing to packet loss the controller reports |
| `www` | `status`, `latency`, `drops`, `uptime`, `xput_up`, `xput_down` | Internet reachability and the last speed test |
| `lan` | `status`, `num_sw`, `num_adopted`, `num_disconnected`, `num_pending`, `num_user` | Switch and wired network health |
| `wlan` | `status`, `num_ap`, `num_adopted`, `num_disconnected`, `num_pending`, `num_user`, `num_guest` | Wireless network health |
| `vpn` | `status`, `remote_user_enabled`, `remote_user_num_active`, `site_to_site_enabled`, `site_to_site_num_active`, `site_to_site_num_inactive` | VPN tunnel connectivity; a limited admin role may get no VPN details |

## Status Values

| Status | Meaning |
|--------|---------|
| `ok` | Subsystem healthy — all devices responding |
| `warning` | Degraded — some devices or links unhealthy |
| `error` | Subsystem down or critical issues |
| `unknown` | Cannot determine status |

## Diagnostic Priority Order

Always check in this order — upstream failures explain downstream symptoms:

1. **WAN first** — if WAN is down, everything internet-dependent fails
2. **LAN (switches)** — if switches are down, APs and wired clients lose connectivity
3. **WLAN** — AP-specific issues (interference, overload, firmware)
4. **VPN** — site-to-site and remote access tunnels

## System Info Fields

`unifi_get_system_info` returns `system_info` with:
- `version` — Controller version
- `uptime` — Controller uptime (seconds)
- `name`, `hostname`, `num_devices`, `num_clients`, `update_available`, `cpu_percent`, `memory_percent` (null when the controller does not report them)

## Quick Health Assessment

| Scenario | Priority | Likely Cause |
|----------|----------|-------------|
| WAN error, everything else warning | P1 | ISP outage or gateway failure |
| LAN error, WLAN warning | P1 | Core switch down, APs lose uplink |
| WLAN warning, rest ok | P2 | AP interference, overload, or firmware issue |
| All ok, alarms present | P3 | Resolved issues or informational events |
| VPN error, rest ok | P2 | Tunnel configuration or remote site issue |

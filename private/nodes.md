# Node inventory

This directory is tracked. It records the real proxy topology but never stores
authentication material.

| Config name | Protocol | Server | Port | Intended pool | Notes |
|---|---|---|---:|---|---|
| `US HTTPS 02` | HTTPS | `us1.fallback.page` | 443 | US | Formerly JP; measured US exit 35.212.192.172 on 2026-09-11 |
| `KR HTTPS 01` | HTTPS | `kr.fallback.page` | 443 | KR | Imported from phone node `kr` |
| `US HTTPS 01` | HTTPS | `us1.fallback.page` | 443 | US | Uses `www.bing.com` as SNI |
| `US TUIC 01` | TUIC v5 | `192.3.243.194` | 51443 | US | Imported from phone node `uh`; verify actual exit country |
| `US HY2 Relay 01` | Hysteria 2 | `139.196.52.175` | 36001 | US | Mainland relay endpoint; verify final exit country |
| `US HY2 01` | Hysteria 2 | `139.196.52.175` | 36000 | US | Mainland relay endpoint; verify final exit country |
| `US HY2 02` | Hysteria 2 | `us2.fallback.page` | 4444 | US | Direct QUIC to us1; port hopping removed, unsupported server-side |
| `CF Edge Direct SG` | Trojan over WebSocket | `edge.fallback.page` | 443 | CF Edge | Normal DNS/Anycast entry |
| `CF Edge CT 01 US` | Trojan over WebSocket | `188.164.248.21` | 443 | CF Edge | China Telecom candidate |
| `CF Edge CT 02 US` | Trojan over WebSocket | `8.35.211.67` | 443 | CF Edge | China Telecom candidate |
| `CF Edge CU 01 US` | Trojan over WebSocket | `104.26.0.109` | 443 | CF Edge | China Unicom candidate |
| `CF Edge CU 02 US` | Trojan over WebSocket | `172.67.66.108` | 443 | CF Edge | China Unicom candidate |
| `CF Edge CM 01 SG` | Trojan over WebSocket | `104.17.107.60` | 443 | CF Edge | China Mobile candidate |
| `CF Edge CM 02 SG` | Trojan over WebSocket | `104.17.160.249` | 443 | CF Edge | China Mobile candidate |

The pool assignments preserve the intent of the exported phone profile. Node
names and ingress locations do not prove the egress country. Verify each node's
public exit IP before relying on the `AI` policy.

## Verified topology (2026-09-06, over SSH)

- `us1.fallback.page` and `us2.fallback.page` both resolve to `35.212.192.172`,
  a GCP instance in The Dalles, Oregon (AS19527). It runs `gost` on TCP 443 as
  the HTTPS proxy and `hysteria` on UDP 4444.
- `139.196.52.175` is an Aliyun Shanghai box (AS37963) that runs **no proxy
  process at all**. It relays purely through nftables DNAT:
  - `udp/36000` -> `35.212.192.172:4444`, i.e. the same hysteria service that
    `US HY2 02` already reaches directly;
  - `udp/36001` -> `192.3.243.194:5000`.
- `192.3.243.194` is ColoCrossing/HostPapa in Los Angeles (AS36352). It serves
  both the TUIC endpoint on 51443 and a second hysteria on 5000.
- us1's hysteria config is `listen: :4444` and its nat PREROUTING chain holds
  only the Docker rule, so nothing backed the `port-hopping=5000-6000`
  parameter that `US HY2 02` used to carry. Probing from a mainland line
  confirmed both `udp/4444` and a port inside the hop range reach the host, so
  the range is open at the GCP firewall but has no listener and no redirect.
  The parameter has been dropped; the node now dials 4444 directly. Restoring
  port-hopping requires a `REDIRECT` rule for 5000-6000 on us1 first.

The Cloudflare entries all use `edge.fallback.page` as TLS SNI and WebSocket
Host. `CF Edge Auto` tests them on the client and selects the best entry for the
current network. Cloudflare Worker egress is not guaranteed to be in the US, so
this group is deliberately excluded from `AI` / `US Only`.

Authentication values live in `~/.config/surge-config/credentials.env`, outside Git.
Start from `private/secrets.example.env`.

## Measured exits (2026-09-11, Asia/Shanghai)

Each request was forced through the individual policy using Surge's
`$httpClient.get({policy: name, ...})`; the active selection was not changed.
Two independent destination responses agreed on country:
[IP.SB](https://api.ip.sb/geoip) and
[Cloudflare trace](https://www.cloudflare.com/cdn-cgi/trace).

| Policy (current name) | IP.SB observed IP | Trace observed IP | Country | Trace destination colo |
|---|---|---|---|---|
| CF Edge Direct SG | 138.2.108.213 | 45.139.226.157 | Singapore (SG) | SIN |
| CF Edge CT 01 US | 104.28.153.4 | 104.28.160.75 | United States (US) | SEA |
| CF Edge CT 02 US | 104.28.165.56 | 104.28.158.203 | United States (US) | LAX |
| CF Edge CU 01 US | 104.28.153.11 | 104.28.153.6 | United States (US) | SEA |
| CF Edge CU 02 US | 104.28.153.6 | 104.28.160.75 | United States (US) | SEA |
| CF Edge CM 01 SG | 138.2.108.213 | 45.139.226.157 | Singapore (SG) | SIN |
| CF Edge CM 02 SG | 138.2.108.213 | 45.139.226.157 | Singapore (SG) | SIN |
| US HTTPS 02 (formerly JP HTTPS 01) | 35.212.192.172 | 35.212.192.172 | United States (US) | SEA |
| US HTTPS 01 | 35.212.192.172 | 35.212.192.172 | United States (US) | SEA |
| KR HTTPS 01 | 104.28.211.29 | 104.28.211.29 | South Korea (KR) | ICN |

The table reports destination-observed exit IPs, not geolocation of ingress
addresses. Trace `colo` is the destination's serving data center. CF IPs differ
between connections/destinations; the country suffix is a dated observation,
not a permanent guarantee. `CF Edge Auto` can switch between SG and US.
`CF SG Auto` and `CF US Auto` limit selection to members observed in that
country, but cannot force the Worker to keep that egress forever.

The old JP name was incorrect: both HTTPS SNI variants reached the same US
exit. It is now `US HTTPS 02`, and `JP Auto` is renamed `US HTTPS Auto`.
There is no verified Japan exit in the current inventory.

## 2026-12-12 additions and Beijing Unicom measurements

- `UX HY2 Direct` (`192.3.243.194:5000/udp`, SNI `hy.fallback.page`): fresh Let's Encrypt EC-256 cert valid through 2027-03-12; `quic.maxIdleTimeout: 60s`; BBR enabled on host.
- `UX HTTPS Direct` (`hy.fallback.page:8443/tcp`, `ux-gost.service`, `gost 3.3.2`, UID-isolated `priority 11995`): direct Beijing Unicom probe observed `192.3.243.194 / US` (LAX), strict TLS verified, HTTP 407 unauth, gstatic 204, OpenAI 401.
- `US2611 HTTPS` (`us2611.fallback.page:443/tcp`) and `US2611 HY2` (`us2611.fallback.page:4444/udp`): GCP `us-west1-c` (`35.212.163.67`, 190 GiB/mo guarded); direct probe observed `35.212.163.67 / US` (SEA), TCP 209 ms, gstatic 204 in 760 ms. Strictly cold standby in `US Backup`.
- `CF Edge CU 01..04` (`104.26.0.109`, `172.67.66.108`, `162.159.135.42`, `104.26.1.109`): all 4 measured landing on CF `HKG` colo from Beijing Unicom (TCP 174–239 ms, HTTP 200 on `edge-bcd7d61c.pages.dev`).

## 2026-12-13 updates

- `us1.fallback.page` / `us2.fallback.page` resolved to `35.212.219.52` (replacing recycled ephemeral IP `35.212.192.172`). Updated `infra` `machines.toml` and Aliyun Shanghai `jump` (`139.196.52.175`) `udp/36000` DNAT + `/etc/sysconfig/iptables` to `35.212.219.52:4444`, restoring `US HY2 01`.
- Tuned `us1` (`35.212.219.52`) kernel stack (`/etc/modules-load.d/bbr.conf`, `/etc/sysctl.d/99-us1-tuning.conf`, `ens4` qdisc `fq`): BBR + `fq`, `tcp_slow_start_after_idle=0`, `tcp_mtu_probing=1`, `tcp_fastopen=3`, 8 MiB `rmem_max`/`wmem_max`, and Hysteria2 `quic.maxIdleTimeout: 60s`.
- `Pixel GoogleVPN LAN` (`192.168.50.211:1080`, bound statically in ASUS DHCP) and `Pixel GoogleVPN Remote` (`100.117.73.3:11080` via Tailscale) measured `162.120.223.197 / US (LAX)` (Google AS15169). Added `Google VPN Auto` / `Google VPN First` and updated `YouTube Auto` (`Google VPN -> UX Only -> CF Edge Auto`, `interval = 600, timeout = 5`) so non-AI YouTube, X, TikTok, Gmail, Reddit, Netflix, and Spotify prefer Google VPN when healthy without touching `Claude`, `AI`, `us1`, or `us2611`.

## 2026-12-20 updates

- `Pixel GoogleVPN Remote` moved from `100.117.73.3:11080` (`com.zw.pixel-socks-fwd`, retired) to direct LAN `192.168.50.211:1080` via Tailscale HA Subnet Router (`mini-pixel-bridge` + `pro15` both advertising and enabled for `192.168.50.0/24`).
- `Pixel GoogleVPN LAN` (`192.168.50.211:1080`) leaked to Beijing Unicom (`114.249.27.128`) while `http://www.gstatic.com/generate_204` still returned `204` in ~102ms from mainland China, preventing failover on iPhone/iPad Wi-Fi. Switched `Pixel GoogleVPN LAN`, `Pixel GoogleVPN Remote`, `YouTube Auto`, and `Google VPN Auto` health checks in `surge.conf` and `shadowrocket.conf` to `http://www.youtube.com/generate_204` (which times out on mainland leak and returns `204` in ~7ms over overseas proxies).

## 2026-12-23 updates

- Tuned `racknerd` (`192.3.243.194`) Hysteria2 (`v2.12.0`) after A/B benchmarking `bbrProfile: aggressive` vs Brutal (N=5, `scripts/bench-network.py`):
  - Backups preserved on `racknerd`: `/etc/hysteria/config.yaml.bak-20261223` and `/etc/sysctl.d/99-ux-tuning.conf.bak-20261223`.
  - Kept Brutal (`ignoreClientBandwidth: false`, `bandwidth: 500 mbps`, Surge `download-bandwidth=300` verified via server log `"tx": 39321600`), QUIC windows (`16/32 MiB` stream, `32/64 MiB` conn, `maxIdleTimeout: 60s`), `32 MiB` UDP kernel buffers in `/etc/sysctl.d/99-ux-tuning.conf` (`0` new `UdpRcvbufErrors`), and idempotent UDP port-hopping (`20000:29999 -> 5000` via `/etc/systemd/system/hysteria-server.service.d/30-port-hopping.conf` using `/usr/sbin/iptables -w 10`; verified live `PREROUTING` hit counters).
  - `UX HY2 Direct` measured `82.73 Mbps` median `[78.05, 95.60]` (1-stream 20 MB `dl.google.com`) and `120.29 Mbps` median `[114.21, 131.67]` (4-stream, matching tonight's `119.3 Mbps` direct `en0` Beijing Unicom ceiling), `0/5` errors, verified exit `192.3.243.194 / US (LAX)`.

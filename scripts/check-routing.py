#!/usr/bin/env python3
"""Check first-match routing with local rules, without remote-provider availability."""
from pathlib import Path
from ipaddress import ip_address, ip_network
import re
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
PREFIX = 'https://raw.githubusercontent.com/KaylaONeal/surge-config/main/'
US1_LEAVES = {'US HY2 02', 'US HY2 01', 'US HTTPS 01'}
UX_LEAVES = {'UX HY2 Direct', 'UX HTTPS Direct'}
US2611_LEAVES = {'US2611 HTTPS', 'US2611 HY2'}
PINNED_ENDPOINTS = {
    'US HTTPS 01': ('https', 'us1.fallback.page', '443'),
    'US HY2 01': ('hysteria2', '139.196.52.175', '36000'),
    'US HY2 02': ('hysteria2', 'us2.fallback.page', '4444'),
    'UX HY2 Direct': ('hysteria2', '192.3.243.194', '5000'),
    'UX HTTPS Direct': ('https', 'hy.fallback.page', '8443'),
    'US2611 HTTPS': ('https', 'us2611.fallback.page', '443'),
    'US2611 HY2': ('hysteria2', 'us2611.fallback.page', '4444'),
}
CLAUDE_PROCESSES = ('/Applications/Claude.app/', '/Applications/Claude Duet.app/')
CLAUDE_DOMAINS = {'anthropic.com', 'claude.ai', 'claude.com', 'claudeusercontent.com',
                  'claude.site', 'claudemcpclient.com', 'claudemcpcontent.com'}


def check(profile):
    sections = {}
    section = None
    for raw in profile.read_text().splitlines():
        line = raw.strip()
        if not line:
            continue
        req_match = re.match(r'^#!REQUIREMENT\s+\S+\s+(.*)$', line)
        if req_match:
            line = req_match.group(1).strip()
        elif line.startswith('#'):
            continue
        if line.startswith('['):
            section = line
            sections[section] = []
        else:
            sections[section].append(line)
    policies = {'DIRECT', 'REJECT'}
    groups = {}
    proxies = {}
    for section in ('[Proxy]', '[Proxy Group]'):
        for line in sections[section]:
            name, value = map(str.strip, line.split('=', 1))
            assert name not in policies, (profile.name, 'duplicate policy', name)
            policies.add(name)
            if section == '[Proxy Group]':
                groups[name] = [p.strip() for p in value.split(',')]
            else:
                proxies[name] = [p.strip() for p in value.split(',')]
    for name, endpoint in PINNED_ENDPOINTS.items():
        assert tuple(proxies.get(name, [])[:3]) == endpoint, (profile.name, name, 'pinned endpoint changed; remeasure egress')
    assert 'sni=hy.fallback.page' in proxies['UX HY2 Direct']
    for name, parts in proxies.items():
        if (parts[1] in {'us1.fallback.page', 'us2.fallback.page', '35.212.192.172', '35.212.219.52'}
                or parts[1:3] == ['139.196.52.175', '36000']):
            assert name in US1_LEAVES, (profile.name, name, 'untracked us1 proxy alias')
        if parts[1] in {'us2611.fallback.page', '35.212.163.67'}:
            assert name in US2611_LEAVES, (profile.name, name, 'untracked us2611 proxy alias')
        chains = [p for p in parts if re.match(r'underlying-proxy\s*=', p)]
        if chains:
            assert (
                name == 'Pixel GoogleVPN Remote'
                and chains == ['underlying-proxy=Tailscale']
                and tuple(parts[:3]) == ('socks5', '192.168.50.211', '1080')
            ), (profile.name, name, 'proxy chaining needs quota-aware review')
    def group_members(parts):
        if parts[0] == 'subnet':
            return [p.split('=', 1)[1].strip() for p in parts[1:] if '=' in p]
        return [p for p in parts[1:] if '=' not in p]

    for name, parts in groups.items():
        members = group_members(parts)
        assert members and all(p in policies for p in members), (name, members)
        if parts[0] == 'smart':
            assert all(p not in groups and p not in {'DIRECT', 'REJECT'} for p in members), (name, 'Smart requires leaf proxies')

    def visit(name, parents):
        assert name not in parents, ('group cycle', parents, name)
        for member in group_members(groups[name]) if name in groups else []:
            if member in groups:
                visit(member, parents + [name])
    for name in groups:
        visit(name, [])
    # The deployed Mac is 5.7.6. HTTPS health checks require Mac 6.10+, even
    # though HTTPS requests in standalone verification scripts are supported.
    if profile.name == 'surge.conf':
        for section in ('[General]', '[Proxy]', '[Proxy Group]'):
            for line in sections[section]:
                for url in re.findall(r'(?:^|,\s*)(?:test-url|internet-test-url|proxy-test-url|url)\s*=\s*([^,\s]+)', line):
                    assert url.startswith('http://'), (profile.name, 'Mac 5.7.6 needs HTTP health-test URLs')
    def exits(name):
        if name not in groups:
            return {name}
        return set().union(*(exits(p) for p in group_members(groups[name])))

    for name in ('Claude', 'US Only'):
        assert exits(name) == US1_LEAVES, (profile.name, name, 'must retain only fixed-us1 transports')
    for name in groups:
        if name not in {'Claude', 'US Only'}:
            assert not exits(name) & US1_LEAVES, (profile.name, name, 'non-Claude group can consume us1 quota')
    # us2611 has a 190 GiB/mo cap: strictly cold standby inside US Backup (and AI via US Backup) ONLY.
    us2611_allowed_groups = {'US Backup', 'AI'}
    for name in groups:
        if name not in us2611_allowed_groups:
            assert not exits(name) & US2611_LEAVES, (profile.name, name, 'bulk/general group must never touch us2611 quota')
    assert not {'US HTTPS Auto', 'US HTTPS 02', 'US TUIC 01', 'US HY2 Relay 01'} & policies
    assert groups['US Only'][0] == ('smart' if profile.name == 'surge.conf' else 'url-test')
    assert groups['Claude'] == ['select', 'US Only']
    assert groups['UX Only'][:3] == ['fallback', 'UX HY2 Direct', 'UX HTTPS Direct']
    assert exits('UX Only') == UX_LEAVES, (profile.name, 'UX must retain only verified 192.3.243.194 transports')
    assert groups['US Backup'][:4] == ['fallback', 'UX Only', 'US2611 HTTPS', 'US2611 HY2'], (
        profile.name, 'US Backup must strictly be fallback with UX Only before us2611 standby')
    assert exits('US Backup') == UX_LEAVES | US2611_LEAVES
    assert exits('US Auto') == UX_LEAVES
    assert groups['Overseas Fast'][:3] == ['fallback', 'UX Only', 'CF Edge Auto']
    assert not exits('Overseas Fast') & (US1_LEAVES | US2611_LEAVES), (profile.name, 'Overseas Fast must never touch us1/us2611')
    assert groups['Fastest'][:4] == ['fallback', 'UX HY2 Direct', 'UX HTTPS Direct', 'KR HTTPS 01']
    assert exits('Fastest') == UX_LEAVES | {'KR HTTPS 01'}
    assert groups['AI'] == ['select', 'US Backup', 'UX Only']
    assert groups['Download'] == ['select', 'UX Only', 'CF Edge Auto']
    gvpn = 'Google VPN' if profile.name == 'surge.conf' else 'Pixel GoogleVPN LAN'
    assert groups['YouTube Auto'][:4] == ['fallback', 'UX Only', gvpn, 'CF Edge Auto']
    assert 'url = http://www.youtube.com/generate_204' in groups['YouTube Auto'], (profile.name, 'YouTube Auto must probe YouTube to detect CN GoogleVPN leak')
    assert groups['YouTube'] == ['select', 'YouTube Auto', 'UX Only', gvpn, 'CF Edge Auto'], 'YouTube prefers UX Only with Google VPN->CF fallback and never us1/us2611'
    assert groups['Google VPN Auto'][:4] == ['fallback', 'UX Only', gvpn, 'CF Edge Auto']
    assert 'url = http://www.youtube.com/generate_204' in groups['Google VPN Auto'], (profile.name, 'Google VPN Auto must probe YouTube to detect CN GoogleVPN leak')
    assert groups['Google VPN First'] == ['select', 'Google VPN Auto', 'UX Only', gvpn, 'CF Edge Auto']
    for gname in ('Overseas Fast', 'Fastest', 'YouTube Auto', 'YouTube', 'Google VPN Auto', 'Google VPN First'):
        assert not exits(gname) & (US1_LEAVES | US2611_LEAVES), (profile.name, gname, 'must never touch us1/us2611')
    if profile.name == 'surge.conf':
        assert 'udp-relay=false' in proxies['Pixel GoogleVPN LAN'], 'Pixel GoogleVPN LAN must disable broken UDP relay'
        assert 'udp-relay=true' not in proxies['Pixel GoogleVPN LAN'], 'Pixel GoogleVPN LAN must not enable UDP relay'
        for pname in ('Pixel GoogleVPN LAN', 'Pixel GoogleVPN Remote'):
            assert 'test-url=http://www.youtube.com/generate_204' in proxies[pname], (pname, 'must test YouTube instead of gstatic')
        gvpn_subnet = [
            (p.split('=', 1)[0].strip().strip('"\''), p.split('=', 1)[1].strip())
            for p in groups['Google VPN'][1:] if '=' in p
        ]
        assert ('ROUTER:192.168.50.1', 'Pixel GoogleVPN LAN') in gvpn_subnet, (
            'Google VPN subnet group must match wired home router ROUTER:192.168.50.1'
        )
        home_lan_subnet = [
            (p.split('=', 1)[0].strip().strip('"\''), p.split('=', 1)[1].strip())
            for p in groups['Home LAN'][1:] if '=' in p
        ]
        assert ('default', 'Tailscale') in home_lan_subnet
        assert ('ROUTER:192.168.50.1', 'DIRECT') in home_lan_subnet
        assert ('SSID:X1', 'DIRECT') in home_lan_subnet
        assert ('SSID:X', 'DIRECT') in home_lan_subnet
        assert not exits('Home LAN') & (US1_LEAVES | US2611_LEAVES), 'Home LAN must never touch us1/us2611'
    cf_leaves = {line.split('=', 1)[0].strip() for line in sections['[Proxy]']
                 if line.startswith('CF Edge ')}
    assert cf_leaves == {'CF Edge CU 01', 'CF Edge CU 02', 'CF Edge CU 03', 'CF Edge CU 04'}, (
        profile.name, 'expected 4 verified HKG CU ingress leaves', cf_leaves)
    assert groups['CF Edge Auto'][0] == 'url-test'
    assert 'interval = 7200' in groups['CF Edge Auto']
    assert exits('CF Edge Auto') == cf_leaves, (profile.name, 'CF Auto must retry only within CF')
    assert groups['Futu'][:3] == ['fallback', 'CF Edge Auto', 'DIRECT']
    assert exits('Futu') == cf_leaves | {'DIRECT'}
    hk_leaves = {'CF HKG 01', 'CF HKG 02'}
    assert groups['CF HKG Auto'][:3] == ['fallback', 'CF HKG 01', 'CF HKG 02']
    assert exits('CF HKG Auto') == hk_leaves, 'HK must never fall back to a different region or DIRECT'
    for line in sections['[Proxy]']:
        if line.split('=', 1)[0].strip() in hk_leaves:
            path = re.search(r'(?:^|,\s*)ws-path=([^,\s]+)', line).group(1)
            pool = parse_qs(urlsplit(path).query).get('proxyip', [''])[0].split(',')
            assert len(pool) == 3 and set(pool) == {'47.239.4.246', '8.212.60.215', '219.76.13.166'}, 'HK proxyIP allowlist changed; remeasure exits'
            assert 'udp-relay=false' in line
    assert 'interval = 7200' in groups['Futu']
    if profile.name == 'surge.conf':
        assert 'evaluate-before-use = false' in groups['CF Edge Auto']
        for line in sections['[Proxy]']:
            if line.startswith('CF Edge '):
                assert 'test-url=http://www.gstatic.com/generate_204' in line, 'CF must test external forwarding'

    for exchange in ('Bybit', 'Binance', 'Gate'):
        assert groups[exchange] == ['select', 'KR HTTPS 01'], (profile.name, exchange, 'exit must stay on verified KR node')

    rules = []
    original = sections['[Rule]']
    for line in original:
        fields = [p.strip() for p in line.split(',')]
        if fields[0] == 'FINAL':
            policy = fields[1]
        elif fields[0] in ('AND', 'OR', 'NOT'):
            policy = fields[-1]
        else:
            policy = fields[2]
        assert policy in policies, (profile.name, 'undefined policy', line)
        # Check every original rule, including remote providers: no unseen list
        # may route arbitrary destinations to us1, even through nested groups.
        if exits(policy) & US1_LEAVES:
            assert policy == 'Claude' and (
                fields[0] == 'DOMAIN-SUFFIX' and fields[1] in CLAUDE_DOMAINS and len(fields) == 3 or
                fields[0] == 'PROCESS-NAME' and fields[1] in CLAUDE_PROCESSES
                and fields[3:] == ['include-children']), (profile.name, 'us1 rule is not an explicit Claude allowlist entry', line)
        if fields[0] == 'RULE-SET' and fields[1].startswith(PREFIX):
            local = ROOT / fields[1][len(PREFIX):]
            assert local.is_file(), local
            for item in local.read_text().splitlines():
                if item and not item.startswith('#'):
                    rules.append(item.split(',')[:2] + [policy])
        else:
            rules.append(fields)

    def route(host, process=None):
        try:
            address = ip_address(host)
        except ValueError:
            address = None
        for fields in rules:
            kind, value = fields[:2]
            if kind in ('AND', 'OR', 'NOT'):
                continue
            if kind == 'FINAL':
                return value
            if kind == 'PROCESS-NAME' and process and (
                    process == value or value.endswith('/') and process.startswith(value)):
                return fields[2]
            if kind in ('IP-CIDR', 'IP-CIDR6') and address is not None and address in ip_network(value):
                return fields[2]
            if (kind == 'DOMAIN' and host == value or
                kind == 'DOMAIN-SUFFIX' and (host == value or host.endswith('.' + value)) or
                kind == 'DOMAIN-KEYWORD' and value in host):
                return fields[2]

    google_ai_hosts = ('gemini.google.com', 'generativelanguage.googleapis.com',
                       'cloudcode-pa.googleapis.com', 'daily-cloudcode-pa.googleapis.com',
                       'autopush-cloudcode-pa.sandbox.googleapis.com',
                       'preprod-daily-cloudcode-pa.sandbox.googleapis.com',
                       'antigravity.google', 'antigravity.goog', 'antigravity-unleash.goog')
    download_hosts = ('persistent.oaistatic.com', 'releases.openai.com',
                      'downloads.claude.ai', 'herdr.dev', 'registry.npmjs.org',
                      'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
                      'github-releases.githubusercontent.com',
                      'storage.googleapis.com', 'dl.google.com')
    cases = {
        **dict.fromkeys(('ntfyx.me', 'staging.ntfyx.me', 'api.ntfyx.me',
                        'api.staging.ntfyx.me', 'app.ntfyx.me', 'app.staging.ntfyx.me',
                        'gateway.ntfyx.me', 'gateway.staging.ntfyx.me', 'status.ntfyx.me',
                        'quant.fallback.page', 'llm-api.fallback.page', 'share.fallback.page',
                        'arb.fallback.page', 'discord.fallback.page',
                        'config.fallback.page', 'notify.fallback.page',
                        'tvsig.fallback.page'), 'US Backup'),
        'pkgs.omarchy.org': 'Overseas Fast', 'stable-mirror.omarchy.org': 'Overseas Fast',
        'telegram.org': 'Overseas Fast', 't.me': 'Overseas Fast',
        'notntfyx.me': 'DIRECT', 'ntfyx.me.example': 'DIRECT',
        'quant.fallback.page.example': 'DIRECT', 'unrelated.fallback.page': 'DIRECT',
        'llm-api.fallback.page.example': 'DIRECT', 'sub.llm-api.fallback.page': 'DIRECT',
        **dict.fromkeys(google_ai_hosts, 'AI'),
        **dict.fromkeys(download_hosts, 'Download'),
        'edgedl.me.gvt1.com': 'Download', 'r1.gvt2.com': 'Download',
        'muse.ai': 'AI', 'auth.muse.ai': 'AI', 'api.muse.ai': 'AI',
        'www.facebook.com': 'AI', 'www.instagram.com': 'AI', 'auth.meta.com': 'AI',
        'humb.apple.com': 'AI',
        **dict.fromkeys((
            'guzzoni.apple.com', 'api.smoot.apple.com', 'gspe1-ssl.ls.apple.com',
            'gs-loc-cn.apple.com', 'apple-relay.apple.com', 'apple-relay.cloudflare.com',
            'apple-relay.fastly-edge.com', 'cp4.cloudflare.com',
            'smp-device-content.apple.com', 'xp.apple.com', 'bag.itunes.apple.com',
            'p150-acsegateway.icloud.com', 'gateway.icloud.com', 'setup.icloud.com',
            'mesu.apple.com', 'gdmf.apple.com',
        ), 'AI'),
        'notmuse.ai': 'DIRECT', 'muse.ai.example': 'DIRECT',
        'api.openai.com': 'AI', 'api.anthropic.com': 'Claude',
        'cdn.oaistatic.com': 'AI', 'notreleases.openai.com': 'AI',
        'androidpublisher.googleapis.com': 'US Backup',
        'releases.openai.com.example': 'DIRECT',
        'sub.registry.npmjs.org': 'DIRECT',
        'notherdr.dev': 'DIRECT', 'herdr.dev.example': 'DIRECT',
        'www.youtube.com': 'YouTube', 'youtu.be': 'YouTube',
        'www.youtube-nocookie.com': 'YouTube', 'i.ytimg.com': 'YouTube',
        'rr1.googlevideo.com': 'YouTube', 'yt3.ggpht.com': 'YouTube',
        'youtubei.googleapis.com': 'YouTube', 'youtube.googleapis.com': 'YouTube',
        'youtubeembeddedplayer.googleapis.com': 'YouTube',
        'video.google.com': 'YouTube', 'youtube-ui.l.google.com': 'YouTube',
        'api.backpack.exchange': 'CF Edge Auto', 'ws.backpack.exchange': 'CF Edge Auto',
        **dict.fromkeys(('polymarket.com', 'gamma-api.polymarket.com',
                        'clob.polymarket.com', 'data-api.polymarket.com',
                        'relayer-v2.polymarket.com', 'ws-subscriptions-clob.polymarket.com',
                        'api.perpetuals.polymarket.com', 'ws.perpetuals.polymarket.com'), 'CF HKG Auto'),
        'notpolymarket.com': 'DIRECT', 'polymarket.com.example': 'DIRECT',
        'backpack.app': 'CF Edge Auto', 'api.binance.com': 'Binance',
        'www.okx.com': 'CF Edge Auto', 'app.hyperliquid.xyz': 'CF Edge Auto',
        'api.jup.ag': 'CF Edge Auto', 'www.coingecko.com': 'CF Edge Auto',
        'www.allthingsassets.com': 'CF Edge Auto', 'priceai.cc': 'CF Edge Auto',
        'fapi.asterdex.com': 'KR Auto',
        'www.binance.com': 'Binance', 'fapi.binance.com': 'Binance',
        'dapi.binance.com': 'Binance', 'stream.binance.com': 'Binance',
        'data.binance.vision': 'Binance', 'public.bnbstatic.com': 'Binance',
        'notbinance.com': 'DIRECT', 'binance.com.example': 'DIRECT',
        'api.gateio.ws': 'Gate', 'fx-ws.gateio.ws': 'Gate', 'gateio.ws': 'Gate',
        'www.gate.io': 'Gate', 'ws.gate.io': 'Gate',
        'www.gate.com': 'Gate', 'api.gate.com': 'Gate',
        'api-testnet.gateapi.io': 'Gate', 'www.gate.tv': 'Gate',
        'notgateio.ws': 'DIRECT', 'gateio.ws.example': 'DIRECT',
        'notgate.com': 'DIRECT', 'gate.com.example': 'DIRECT',
        'www.bybit.com': 'Bybit', 'api.bybit.com': 'Bybit',
        'stream.bybit.com': 'Bybit', 'api2.bybit.com': 'Bybit',
        'www.bybitglobal.com': 'Bybit', 'www.bybit.global': 'Bybit',
        'www.bytick.com': 'Bybit', 'www.by-tick.com': 'Bybit',
        'fh-static.bycsi.com': 'Bybit',
        'notbybit.com': 'DIRECT', 'bybit.com.example': 'DIRECT',
        'www.google.com': 'US Backup', 'maps.googleapis.com': 'US Backup',
        'www.gstatic.com': 'US Backup', 'lh3.googleusercontent.com': 'US Backup',
        **dict.fromkeys(('mail.google.com', 'gmail.com', 'imap.gmail.com', 'inbox.google.com',
                        'mail-attachment.googleusercontent.com', 'x.com', 'api.x.com',
                        'twitter.com', 'pbs.twimg.com', 't.co', 'www.tiktok.com',
                        'api.tiktokv.com', 'v16.tiktokcdn.com', 'www.reddit.com',
                        'i.redd.it'), 'Google VPN First'),
        'chatgpt.com': 'AI', 'claude.ai': 'Claude',
        **dict.fromkeys(('ibkr.com', 'www.interactivebrokers.com', 'gateway.ibllc.com'), 'US Backup'),
        'gateway.ibllc.com.cn': 'DIRECT', 'notibkr.com': 'DIRECT', 'ibkr.com.example': 'DIRECT',
        'morpho.org': 'CF Edge Auto', 'api.morpho.org': 'CF Edge Auto',
        'www.taobao.com': 'DIRECT', 'kdb.corp.kuaishou.com': 'DIRECT',
        'kim-api1.qingque.cn': 'DIRECT', 'kim-api1.qingque.co': 'DIRECT',
        'open.kuaishouzt.com': 'DIRECT', 'api.kwaizt.com': 'DIRECT',
        'im-download.kwaim.com': 'DIRECT', 'h1.static.yximgs.com': 'DIRECT',
        'v11.kwaicdn.com': 'DIRECT', 'xyzcdn.net': 'DIRECT',
        'amap.com': 'DIRECT', 'bilivideo.com': 'DIRECT',
        'adlp.corp.kuaishou.com': 'REJECT', 'muf.app-ads-services.com': 'REJECT',
        'unknown.example': 'DIRECT',
        'notbackpack.exchange': 'DIRECT', 'backpack.exchange.example': 'DIRECT',
        'api.cloudflare.com': 'DIRECT',
        'quant-kclaw.pages.dev': 'DIRECT',
        **dict.fromkeys(('trade.futunn.com', 'openapi.futunn.com', 'api5.futunn.com',
                        'q.futunn.com', 'collect.futunn.com', 'fututrade.com',
                        'api.fututrade.com', 'qtcardfthk.futufin.com', 'futuesop.com',
                        'www.futuhk.com', 'cdn.futustatic.com', 'www.moomoo.com',
                        'collect.us.moomoocrypto.com'), 'Futu'),
        'notfutunn.com': 'DIRECT', 'futunn.com.example': 'DIRECT',
        'notfututrade.com': 'DIRECT', 'fututrade.com.example': 'DIRECT',
    }
    futu_rules = [line for line in original if ',Futu' in line]
    assert len(futu_rules) >= 46
    fast_path = original.index('GEOIP,CN,DIRECT,no-resolve')
    assert all(original.index(line) < fast_path for line in futu_rules), 'Futu shadowed by domestic routing'
    # Phone traffic has no macOS process identity. Cover literal IPs directly,
    # including the edges of each declared subnet, without widening /32 hosts.
    futu_networks = [line.split(',') for line in futu_rules if line.startswith('IP-CIDR,')]
    assert len(futu_networks) >= 65, (profile.name, 'missing Futu access points')
    for fields in futu_networks:
        assert fields[3:] == ['no-resolve'], fields
        network = ip_network(fields[1])
        for address in (network.network_address, network.broadcast_address):
            assert route(str(address)) == 'Futu', (profile.name, address, 'phone IP bypassed')
    cases.update(dict.fromkeys(('futuapi.com', 'api.futuin.com', 'cdn.qtlcdn.com',
                              'shortconn.im.qcloud.com', 'shortconnv6.im.qcloud.com',
                              'loginv6.im.qcloud.com', '9oju31.launches.appsflyersdk.com',
                              'sgqt0j.launches.appsflyersdk.com', 'cg.play-analytics.com',
                              '106.55.66.56', '170.106.201.247', '43.153.191.169',
                              '124.156.234.231', '43.163.63.148', '47.254.236.220'), 'Futu'))
    cases.update(dict.fromkeys(('futuapi.com.example', 'notfutuin.com',
                              'qtlcdn.com.example', 'unrelated.im.qcloud.com',
                              'other.launches.appsflyersdk.com', '43.163.63.149',
                              '47.254.236.221', '192.168.1.1'), 'DIRECT'))
    cases['192.168.50.12'] = 'Home LAN' if profile.name == 'surge.conf' else 'DIRECT'
    cases['192.168.50.211'] = 'Home LAN' if profile.name == 'surge.conf' else 'DIRECT'
    cases['100.117.73.3'] = 'Tailscale' if profile.name == 'surge.conf' else 'DIRECT'
    cases.update(dict.fromkeys(('139.196.52.175', '49.235.132.171',
                                'derp20c.tailscale.com', 'derp26c.tailscale.com'), 'DIRECT'))
    cases.update(dict.fromkeys(('controlplane.tailscale.com', 'login.tailscale.com',
                                'console.tailscale.com', 'api.tailscale.com',
                                'log.tailscale.com'), 'US Backup'))
    opend = '/Applications/Futu_OpenD.app/Contents/MacOS/Futu_OpenD'
    process_rule = f'PROCESS-NAME,{opend},Futu'
    if profile.name == 'surge.conf':
        assert original.count(process_rule) == 1
        assert f'#!MACOS-ONLY\n{process_rule}' in profile.read_text()
        assert 'evaluate-before-use = false' in groups['Futu']
        for host in ('170.106.47.242', '106.55.66.56', '47.250.12.193', 'unknown.example'):
            assert route(host, opend) == 'Futu', (host, 'OpenD public destination bypassed')
        assert route('192.168.50.12', opend) == 'Home LAN', 'Home LAN traffic from OpenD must use Home LAN'
        assert route('192.168.1.1', opend) == 'DIRECT', 'Non-home LAN must remain direct'
        assert route('unknown.example', '/tmp/Futu_OpenD') == 'DIRECT', 'Process path must be exact'
        claude_bin = '/Applications/Claude.app/Contents/MacOS/Claude'
        duet_helper = ('/Applications/Claude Duet.app/Contents/XPCServices/AiboComputerUseHelper.xpc'
                       '/Contents/MacOS/AiboComputerUseHelper')
        for app in CLAUDE_PROCESSES:
            rule = f'PROCESS-NAME,{app},Claude,include-children'
            assert original.count(rule) == 1, (profile.name, 'missing/duplicate Claude process rule', app)
            assert f'#!MACOS-ONLY\n{rule}' in profile.read_text()
        for process in (claude_bin, duet_helper, '/Applications/Claude Duet.app/Contents/MacOS/Aibo'):
            for host in ('unknown.example', 'accounts.google.com', 'github.com', 'api.openai.com', '8.8.8.8'):
                assert route(host, process) == 'Claude', (host, process, route(host, process))
            assert route('192.168.50.12', process) == 'Home LAN', 'Home LAN must use Home LAN for Claude apps'
            assert route('192.168.1.1', process) == 'DIRECT', 'Non-home LAN must remain direct for Claude apps'
            assert route('downloads.claude.ai', process) == 'Download', 'Claude installers must avoid us1'
        assert route('unknown.example', '/Applications/ClaudeX.app/Contents/MacOS/ClaudeX') == 'DIRECT'
        assert route('unknown.example', '/Applications/Claude.app') == 'DIRECT'
    else:
        assert process_rule not in original, 'macOS process rule must not enter Shadowrocket'
        assert not any(line.startswith('PROCESS-NAME,') for line in original), 'macOS process rules must not enter Shadowrocket'
    if profile.name == 'surge.conf':
        cases.update(dict.fromkeys(('argotunnel.com', 'region1.v2.argotunnel.com',
                                   'region2.v2.argotunnel.com'), 'US Backup'))
        cases['pro15-rex.tail2127dd.ts.net'] = 'Tailscale'
        cases['air-rex.tail2127dd.ts.net'] = 'Tailscale'
        tunnel_rule = 'DOMAIN-SUFFIX,argotunnel.com,US Backup'
        assert original.count(tunnel_rule) == 1, (profile.name, 'missing native tunnel route')
        assert all(original.index(tunnel_rule) < i for i, line in enumerate(original)
                   if line.startswith(('RULE-SET,', 'DOMAIN-SET,'))), (profile.name, 'Tunnel route shadowed')
        ts_rule = 'DOMAIN-SUFFIX,tail2127dd.ts.net,Tailscale'
        lan_idx = next(i for i, line in enumerate(original) if '/Lan/Lan.list,DIRECT' in line)
        assert original.index(ts_rule) < lan_idx, (profile.name, 'Tailscale rule shadowed by Lan.list')
        real_ip_line = next(line for line in sections['[General]'] if line.startswith('always-real-ip'))
        for ts_host in ('controlplane.tailscale.com', 'log.tailscale.com'):
            assert ts_host in real_ip_line, (profile.name, 'TailscaleKit IP_BOUND_IF needs real IP', ts_host)
    for domain in CLAUDE_DOMAINS:
        rule = f'DOMAIN-SUFFIX,{domain},Claude'
        assert original.count(rule) == 1, (profile.name, 'missing/duplicate Claude rule', domain)
        assert all(original.index(rule) < i for i, line in enumerate(original)
                   if any(provider in line for provider in ('rules/ai-extra.list', 'rules/proxy-extra.list',
                          'ChinaMax_Domain.list', '/ruleset/direct.txt', '/ruleset/proxy.txt',
                          'Global_Domain.list', '/Global/Global.list'))), (profile.name, 'Claude rule shadowed', domain)
        cases[domain] = cases[f'api.{domain}'] = 'Claude'
        cases[f'not{domain}'] = cases[f'{domain}.example'] = 'DIRECT'
    cases['notdownloads.claude.ai'] = 'Claude'
    cases['downloads.claude.ai.example'] = 'DIRECT'
    for host, expected in cases.items():
        assert route(host) == expected, (profile.name, host, route(host), expected)
    assert original[-1] == 'FINAL,DIRECT', (profile.name, 'unknown traffic must stay direct')
    for host in download_hosts:
        rule = f'DOMAIN,{host},Download'
        assert original.count(rule) == 1, (profile.name, 'missing/duplicate download rule', host)
        assert all(original.index(rule) < i for i, line in enumerate(original)
                   if any(provider in line for provider in ('DOMAIN-SUFFIX,openai.com,',
                          'DOMAIN-SUFFIX,oaistatic.com,', 'DOMAIN-SUFFIX,claude.ai,',
                          'rules/ai-extra.list', 'ChinaMax_Domain.list', '/ruleset/direct.txt',
                          '/GitHub/GitHub.list', '/Developer/Developer.list', '/ruleset/proxy.txt',
                          'Global_Domain.list', '/Global/Global.list'))), (profile.name, 'Download rule shadowed', host)
    for rule in ('DOMAIN-SUFFIX,muse.ai,AI', 'DOMAIN,www.facebook.com,AI',
                 'DOMAIN,www.instagram.com,AI', 'DOMAIN,auth.meta.com,AI'):
        assert original.count(rule) == 1, (profile.name, 'missing/duplicate Muse rule', rule)
        assert all(original.index(rule) < i for i, line in enumerate(original)
                   if any(provider in line for provider in ('rules/ai-extra.list', 'rules/proxy-extra.list',
                          'ChinaMax_Domain.list', '/ruleset/direct.txt', '/ruleset/proxy.txt',
                          'Global_Domain.list', '/Global/Global.list'))), (profile.name, 'Muse rule shadowed', rule)
    for host in google_ai_hosts:
        rule = f'DOMAIN-SUFFIX,{host},AI'
        assert original.count(rule) == 1, (profile.name, 'missing/duplicate inline AI rule', host)
        assert all(original.index(rule) < i for i, line in enumerate(original)
                   if any(provider in line for provider in ('DOMAIN-SUFFIX,google.com,',
                          'DOMAIN-SUFFIX,googleapis.com,', 'rules/proxy-extra.list',
                          'ChinaMax_Domain.list', '/ruleset/direct.txt', '/Google/Google.list'))), (profile.name, 'AI rule shadowed', host)
    # Geo-sensitive domains must be inline and precede every broad provider,
    # including an old cached proxy-extra list that still routes Bybit to CF.
    bybit_hosts = ('bybit.com', 'bybitglobal.com', 'bybit.global', 'bytick.com', 'by-tick.com', 'bycsi.com')
    broad = ('rules/proxy-extra.list', 'ChinaMax_Domain.list', '/ruleset/direct.txt',
             '/ruleset/proxy.txt', 'Global_Domain.list', '/Global/Global.list')
    exchange_hosts = dict.fromkeys(bybit_hosts, 'Bybit')
    exchange_hosts.update(dict.fromkeys(('binance.com', 'binance.vision', 'bnbstatic.com'), 'Binance'))
    exchange_hosts.update(dict.fromkeys(('gateio.ws', 'gate.io', 'gate.com', 'gateapi.io', 'gate.tv'), 'Gate'))
    for host, policy in exchange_hosts.items():
        rule = f'DOMAIN-SUFFIX,{host},{policy}'
        assert original.count(rule) == 1, (profile.name, 'missing/duplicate inline exchange rule', host)
        assert all(original.index(rule) < i for i, line in enumerate(original)
                   if any(provider in line for provider in broad)), (profile.name, 'Exchange rule shadowed', host)
    youtube = next(i for i, line in enumerate(original) if '/YouTube/YouTube.list,' in line)
    assert sum('/YouTube/YouTube.list,' in line for line in original) == 1
    assert original[youtube].endswith(',YouTube')
    for i, line in enumerate(original):
        if any(s in line for s in ('DOMAIN-SUFFIX,google.com,', 'DOMAIN-SUFFIX,googleapis.com,',
                                    'ChinaMax_Domain.list', '/ruleset/direct.txt', '/Google/Google.list')):
            assert youtube < i, ('YouTube shadowed by broad rule', line)
    tiktok = next(i for i, line in enumerate(original) if '/TikTok/TikTok.list,' in line)
    assert sum('/TikTok/TikTok.list,' in line for line in original) == 1
    assert original[tiktok].endswith(',Google VPN First')
    for i, line in enumerate(original):
        if any(s in line for s in ('ChinaMax_Domain.list', '/ruleset/direct.txt',
                                    'Global_Domain.list', '/Global/Global.list', '/ruleset/proxy.txt')):
            assert tiktok < i, (profile.name, 'TikTok shadowed by broad rule', line)
    for media_suffix in ('/Twitter/Twitter.list,Google VPN First', '/Netflix/Netflix.list,Google VPN First', '/Spotify/Spotify.list,Google VPN First'):
        assert any(line.endswith(media_suffix) for line in original), (profile.name, 'missing Google VPN First media list', media_suffix)
    if profile.name == 'surge.conf':
        sys_idx = original.index('RULE-SET,SYSTEM,DIRECT')
        for host in ('guzzoni.apple.com', 'gspe1-ssl.ls.apple.com', 'gs-loc-cn.apple.com', 'apple-relay.cloudflare.com', 'cp4.cloudflare.com'):
            idx = next(i for i, l in enumerate(original) if l == f'DOMAIN,{host},AI')
            assert idx < sys_idx, (profile.name, 'Apple AI rule shadowed by RULE-SET,SYSTEM,DIRECT', host)
    for vendor_suffix in ('/Apple/Apple.list,Apple', '/Microsoft/Microsoft.list,Microsoft', '/Steam/Steam.list,DIRECT'):
        vendor_idx = next(i for i, line in enumerate(original) if line.endswith(vendor_suffix))
        assert sum(line.endswith(vendor_suffix) for line in original) == 1, (profile.name, 'duplicate vendor rule', vendor_suffix)
        for i, line in enumerate(original):
            if any(s in line for s in ('Global_Domain.list', '/Global/Global.list', '/ruleset/proxy.txt')):
                assert vendor_idx < i, (profile.name, vendor_suffix, 'shadowed by broad global list', line)
    print(f'OK {profile.name}: policy references, cycles, region pools, rule priority, {len(cases)} routes')


for name in ('surge.conf', 'shadowrocket.conf'):
    check(ROOT / name)

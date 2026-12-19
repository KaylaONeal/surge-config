#!/usr/bin/env python3
"""Check first-match routing, isolation, and hygiene for standalone CF + UX profiles."""
from ipaddress import ip_address, ip_network
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
PREFIX = 'https://raw.githubusercontent.com/KaylaONeal/surge-config/main/'
CF_LEAVES = {'CF Edge CU 01', 'CF Edge CU 02', 'CF Edge CU 03', 'CF Edge CU 04'}
UX_LEAVES = {'UX HY2 Direct', 'UX HTTPS Direct'}
PINNED_ENDPOINTS = {
    'CF Edge CU 01': ('trojan', '104.26.0.109', '443'),
    'CF Edge CU 02': ('trojan', '172.67.66.108', '443'),
    'CF Edge CU 03': ('trojan', '162.159.135.42', '443'),
    'CF Edge CU 04': ('trojan', '104.26.1.109', '443'),
    'UX HY2 Direct': ('hysteria2', '192.3.243.194', '5000'),
    'UX HTTPS Direct': ('https', 'hy.fallback.page', '8443'),
}
FORBIDDEN_SUBSTRINGS = (
    'us1',
    'us2611',
    'kr.fallback.page',
    '139.196.52.175',
    '192.168.50.211',
    'kuaishou',
    'qingque',
    'futu',
    'ibkr',
    'http-api',
    'Tailscale',
    'HTTP_API_KEY',
    'US2611_',
)
ALLOWED_PLACEHOLDERS = {
    'EDGETUNNEL_UUID',
    'HY2_PASSWORD',
    'HTTPS_USERNAME',
    'HTTPS_PASSWORD',
    'SURGE_MANAGED_URL',
}


def check(profile: Path) -> None:
    text = profile.read_text()
    for forbidden in FORBIDDEN_SUBSTRINGS:
        assert forbidden.lower() not in text.lower(), (profile.name, 'forbidden substring', forbidden)

    placeholders = set(re.findall(r'__([A-Z0-9_]+)__', text))
    expected_placeholders = ALLOWED_PLACEHOLDERS if profile.name == 'surge.conf' else (ALLOWED_PLACEHOLDERS - {'SURGE_MANAGED_URL'})
    assert placeholders == expected_placeholders, (profile.name, 'unexpected placeholders', placeholders)

    sections: dict[str, list[str]] = {}
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('['):
            section = line
            sections[section] = []
        else:
            assert section is not None, (profile.name, 'line outside section', line)
            sections[section].append(line)

    if profile.name == 'surge.conf':
        assert text.splitlines()[0] == '#!MANAGED-CONFIG __SURGE_MANAGED_URL__ interval=86400 strict=false'
        for line in sections['[General]']:
            key = line.split('=', 1)[0].strip()
            assert key not in {'bypass-system', 'bypass-tun', 'bypass-dns', 'encrypted-dns-server', 'hijack-dns'}, (
                profile.name, 'forbidden Surge General key', key)
        for section_name in ('[General]', '[Proxy]', '[Proxy Group]'):
            for line in sections[section_name]:
                for url in re.findall(r'(?:^|,\s*)(?:test-url|internet-test-url|proxy-test-url|url)\s*=\s*([^,\s]+)', line):
                    assert url.startswith('http://'), (profile.name, 'Mac 5.7.6 needs HTTP health-test URLs', url)
    else:
        for line in sections['[General]']:
            key = line.split('=', 1)[0].strip()
            assert key != 'encrypted-dns-server', (profile.name, 'encrypted-dns-server forbidden')

    policies = {'DIRECT', 'REJECT'}
    groups: dict[str, list[str]] = {}
    proxies: dict[str, list[str]] = {}
    for section_name in ('[Proxy]', '[Proxy Group]'):
        for line in sections[section_name]:
            name, value = map(str.strip, line.split('=', 1))
            assert name not in policies, (profile.name, 'duplicate policy', name)
            policies.add(name)
            parts = [p.strip() for p in value.split(',')]
            if section_name == '[Proxy Group]':
                groups[name] = parts
            else:
                proxies[name] = parts

    assert set(proxies) == (CF_LEAVES | UX_LEAVES), (profile.name, 'unexpected proxy set', set(proxies))
    for name, endpoint in PINNED_ENDPOINTS.items():
        assert tuple(proxies[name][:3]) == endpoint, (profile.name, name, proxies[name][:3], endpoint)
    assert 'sni=hy.fallback.page' in proxies['UX HY2 Direct']
    for cf_name in CF_LEAVES:
        assert 'sni=edge-bcd7d61c.pages.dev' in proxies[cf_name]
        assert 'udp-relay=false' in proxies[cf_name]
        if profile.name == 'surge.conf':
            assert 'test-url=http://www.gstatic.com/generate_204' in proxies[cf_name]

    def group_members(parts: list[str]) -> list[str]:
        return [p for p in parts[1:] if '=' not in p]

    for name, parts in groups.items():
        members = group_members(parts)
        assert members and all(p in policies for p in members), (profile.name, name, members)

    def visit(name: str, parents: list[str]) -> None:
        assert name not in parents, (profile.name, 'group cycle', parents, name)
        for member in group_members(groups[name]):
            if member in groups:
                visit(member, parents + [name])

    for name in groups:
        visit(name, [])

    def exits(name: str) -> set[str]:
        if name not in groups:
            return {name}
        return set().union(*(exits(m) for m in group_members(groups[name])))

    assert groups['UX'][:3] == ['fallback', 'UX HY2 Direct', 'UX HTTPS Direct']
    assert exits('UX') == UX_LEAVES
    assert groups['CF Edge'][0] == 'url-test'
    assert 'interval = 7200' in groups['CF Edge']
    assert set(group_members(groups['CF Edge'])) == CF_LEAVES
    assert exits('CF Edge') == CF_LEAVES
    assert groups['Proxy Auto'][:3] == ['fallback', 'CF Edge', 'UX']
    assert exits('Proxy Auto') == CF_LEAVES | UX_LEAVES
    assert groups['AI'] == ['select', 'UX']
    assert exits('AI') == UX_LEAVES
    assert groups['Google'] == ['select', 'UX', 'CF Edge']
    assert groups['YouTube'] == ['select', 'UX', 'CF Edge']
    assert groups['Proxy'] == ['select', 'Proxy Auto', 'CF Edge', 'UX', 'DIRECT']
    assert groups['AdBlock'] == ['select', 'REJECT', 'DIRECT']
    assert groups['Apple'] == ['select', 'DIRECT', 'Proxy']
    assert groups['Microsoft'] == ['select', 'DIRECT', 'Proxy']

    rules: list[list[str]] = []
    original = sections['[Rule]']
    for line in original:
        fields = [p.strip() for p in line.split(',')]
        policy = fields[1] if fields[0] == 'FINAL' else fields[2]
        assert policy in policies, (profile.name, 'undefined policy', line)
        if profile.name == 'shadowrocket.conf':
            assert not line.startswith('PROCESS-NAME,'), (profile.name, 'PROCESS-NAME forbidden', line)
        if fields[0] == 'RULE-SET' and fields[1].startswith(PREFIX):
            local = ROOT / fields[1][len(PREFIX):]
            assert local.is_file(), local
            for item in local.read_text().splitlines():
                item = item.strip()
                if item and not item.startswith('#'):
                    rules.append([p.strip() for p in item.split(',')[:2]] + [policy])
        else:
            rules.append(fields)

    assert original[-1] == 'FINAL,DIRECT', (profile.name, 'FINAL must be DIRECT')

    def route(host: str) -> str:
        try:
            address = ip_address(host)
        except ValueError:
            address = None
        for fields in rules:
            kind, value = fields[:2]
            if kind == 'FINAL':
                return value
            if kind in ('IP-CIDR', 'IP-CIDR6') and address is not None and address in ip_network(value):
                return fields[2]
            if (
                (kind == 'DOMAIN' and host == value)
                or (kind == 'DOMAIN-SUFFIX' and (host == value or host.endswith('.' + value)))
                or (kind == 'DOMAIN-KEYWORD' and value in host)
            ):
                return fields[2]
        raise AssertionError(f'No matching rule for {host}')

    cases = {
        # OpenAI / Codex -> AI (UX)
        'api.openai.com': 'AI',
        'auth.openai.com': 'AI',
        'chatgpt.com': 'AI',
        'releases.openai.com': 'AI',
        'cdn.oaistatic.com': 'AI',
        'persistent.oaistatic.com': 'AI',
        'files.oaiusercontent.com': 'AI',
        # Claude -> AI (UX)
        'claude.ai': 'AI',
        'api.anthropic.com': 'AI',
        'downloads.claude.ai': 'AI',
        # Google AI / Antigravity -> AI (UX)
        'gemini.google.com': 'AI',
        'aistudio.google.com': 'AI',
        'generativelanguage.googleapis.com': 'AI',
        'cloudcode-pa.googleapis.com': 'AI',
        'daily-cloudcode-pa.googleapis.com': 'AI',
        'antigravity.google': 'AI',
        'antigravity.goog': 'AI',
        'antigravity-unleash.goog': 'AI',
        # Coding agents / other AI -> AI (UX)
        'cursor.com': 'AI',
        'opencode.ai': 'AI',
        'www.perplexity.ai': 'AI',
        'openrouter.ai': 'AI',
        # YouTube -> YouTube (defaults to UX)
        'www.youtube.com': 'YouTube',
        'youtu.be': 'YouTube',
        'rr1.googlevideo.com': 'YouTube',
        # Google -> Google (defaults to UX)
        'www.google.com': 'Google',
        'maps.googleapis.com': 'Google',
        'mail.google.com': 'Google',
        'gmail.com': 'Google',
        'dl.google.com': 'Google',
        'www.gstatic.com': 'Google',
        # Overseas -> Proxy (Proxy Auto: CF Edge -> UX)
        'telegram.org': 'Proxy',
        't.me': 'Proxy',
        'x.com': 'Proxy',
        'twitter.com': 'Proxy',
        'github.com': 'Proxy',
        'raw.githubusercontent.com': 'Proxy',
        # Domestic / LAN -> DIRECT
        'www.taobao.com': 'DIRECT',
        'weixin.qq.com': 'DIRECT',
        'www.baidu.com': 'DIRECT',
        '192.168.1.1': 'DIRECT',
        '10.0.0.1': 'DIRECT',
        # Blacklist mode fallback -> DIRECT
        'unknown.example': 'DIRECT',
    }

    for host, expected in cases.items():
        actual = route(host)
        assert actual == expected, (profile.name, host, actual, expected)

    # Ensure AI & YouTube precede broad Google and domestic/Global lists
    google_idx = next(i for i, line in enumerate(original) if line == 'DOMAIN-SUFFIX,google.com,Google')
    sukka_ai_idx = next(i for i, line in enumerate(original) if 'ruleset.skk.moe/List/non_ip/ai.conf,AI' in line)
    yt_idx = next(i for i, line in enumerate(original) if '/YouTube/YouTube.list,YouTube' in line)
    assert sukka_ai_idx < google_idx, (profile.name, 'AI ruleset must precede google.com')
    assert yt_idx < google_idx, (profile.name, 'YouTube ruleset must precede google.com')

    # Ensure Apple/Microsoft/Steam precede broad Global/proxy lists
    broad_global_idx = min(
        i for i, line in enumerate(original)
        if any(s in line for s in ('Global_Domain.list', '/Global/Global.list', '/ruleset/proxy.txt'))
    )
    for vendor_suffix in ('/Apple/Apple.list,Apple', '/Microsoft/Microsoft.list,Microsoft', '/Steam/Steam.list,DIRECT'):
        vendor_idx = next(i for i, line in enumerate(original) if line.endswith(vendor_suffix))
        assert vendor_idx < broad_global_idx, (profile.name, vendor_suffix, 'shadowed by broad global list')

    print(f'OK cf-ux/{profile.name}: 6 leaves, strict isolation, {len(cases)} routes')


for name in ('surge.conf', 'shadowrocket.conf'):
    check(ROOT / 'profiles' / 'cf-ux' / name)

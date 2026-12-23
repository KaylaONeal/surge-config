#!/usr/bin/env bash
set -uo pipefail

repo_dir=$(cd "$(dirname "$0")/.." && pwd)
repo_raw_prefix=https://raw.githubusercontent.com/KaylaONeal/surge-config/main/
failed=0

python3 "$repo_dir/scripts/check-routing.py" || failed=1
python3 "$repo_dir/scripts/check-cf-ux-routing.py" || failed=1

urls=$(
  grep -hEo '^(RULE-SET|DOMAIN-SET),https://[^,[:space:]]+\.(list|txt|conf)' \
    "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf" \
    "$repo_dir/profiles/cf-ux/surge.conf" "$repo_dir/profiles/cf-ux/shadowrocket.conf" |
    sed -E 's/^(RULE-SET|DOMAIN-SET),//' |
    sort -u
)

for url in $urls; do
  if [[ "$url" == "$repo_raw_prefix"* ]]; then
    relative_path=${url#"$repo_raw_prefix"}
    if [[ -f "$repo_dir/$relative_path" ]]; then
      echo "OK $url (local)"
      continue
    fi
  fi

  # Only fetch the first byte. Some upstream rule sets are several megabytes;
  # downloading every file made this reachability check slow and flaky.
  status=$(curl -sS -o /dev/null -w '%{http_code}' --range 0-0 --max-time 25 --retry 2 "$url")
  if [[ "$status" == 200 || "$status" == 206 ]]; then
    echo "OK $url"
  else
    echo "FAIL $url (HTTP $status)" >&2
    failed=1
  fi
done

# AI routing must remain safe even when every external RULE-SET is unavailable.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  for domain in \
    openai.com chatgpt.com oaistatic.com oaiusercontent.com sora.com \
    muse.ai; do
    if ! grep -Eq "^DOMAIN-SUFFIX,${domain//./\\.},AI$" "$profile"; then
      echo "FAIL $profile missing inline AI rule for $domain" >&2
      failed=1
    fi
  done

  for domain in anthropic.com claude.ai claude.com claudeusercontent.com claude.site \
    claudemcpclient.com claudemcpcontent.com; do
    if ! grep -Fqx "DOMAIN-SUFFIX,$domain,Claude" "$profile"; then
      echo "FAIL $profile missing inline Claude allowlist rule for $domain" >&2
      failed=1
    fi
  done

  if ! grep -Eq '^RULE-SET,https://raw\.githubusercontent\.com/KaylaONeal/surge-config/main/rules/ai-extra\.list,AI$' "$profile"; then
    echo "FAIL $profile does not use the maintained AI rule list" >&2
    failed=1
  fi

  if ! grep -Fqx 'FINAL,DIRECT' "$profile" || grep -Eq '^FINAL,(Fallback|Proxy|CF Edge Auto)$' "$profile"; then
    echo "FAIL $profile must hard-route unknown traffic to DIRECT" >&2
    failed=1
  fi

  # A bare GEOIP,CN rule forces a DNS resolution before Surge can pick a policy,
  # which is what this guard exists to prevent. GEOIP,CN,DIRECT,no-resolve does
  # the opposite: it only matches destinations that are already literal IPs (how
  # WeChat dials its servers) and short-circuits them before the large lists, so
  # it is allowed.
  if grep -Eq '^(Domestic|Fallback) = ' "$profile" ||
     grep -E '^GEOIP,CN,' "$profile" | grep -qv ',no-resolve$'; then
    echo "FAIL $profile domestic/unknown traffic must not use a remembered group or GEOIP lookup" >&2
    failed=1
  fi

  if ! grep -Fqx 'AI = select, US Backup, UX Only' "$profile"; then
    echo "FAIL $profile non-Claude AI must use US Backup (UX primary -> us2611 standby)" >&2
    failed=1
  fi

  # Claude alone may consume us1 quota. Only three transports land there:
  #   US HTTPS 01  -> us1:443/tcp   (gost)
  #   US HY2 02    -> us1:4444/udp  (hysteria, direct)
  #   US HY2 01    -> 139.196.52.175:36000/udp, DNAT'd to us1:4444
  # UX HY2 Direct lands on 192.3.243.194 instead, and US Auto / Fastest are
  # general-purpose pools and may not appear here.
  # check-routing.py also rejects indirect us1 references from every other
  # group and any rule outside the exact Claude domain allowlist.
  for group in 'US Only' 'Claude'; do
    line=$(grep -E "^${group} = " "$profile")
    if [[ -z "$line" ]]; then
      echo "FAIL $profile missing the ${group} policy group" >&2
      failed=1
      continue
    fi
    if grep -Eq '(UX HY2 Direct|UX Only|US Auto|Fastest)' <<<"$line"; then
      echo "FAIL $profile ${group} contains a member that does not exit from us1" >&2
      failed=1
    fi
  done

  # port-hopping needs a server-side redirect covering the range. us1 has none,
  # so the parameter would silently break the only direct QUIC path to it.
  if grep -E '^US HY2 02 = ' "$profile" | grep -q 'port-hopping'; then
    echo "FAIL $profile US HY2 02 uses port-hopping, which us1 does not redirect" >&2
    failed=1
  fi
done

surge_domestic_set='DOMAIN-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/ChinaMax/ChinaMax_Domain.list,DIRECT'
surge_overseas_set='DOMAIN-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/Global/Global_Domain.list,Overseas Fast'
shadowrocket_domestic_set='RULE-SET,https://raw.githubusercontent.com/Loyalsoldier/surge-rules/release/ruleset/direct.txt,DIRECT'
shadowrocket_overseas_set='RULE-SET,https://raw.githubusercontent.com/Loyalsoldier/surge-rules/release/ruleset/proxy.txt,Overseas Fast'
if ! grep -Fqx "$surge_domestic_set" "$repo_dir/surge.conf"; then
  echo "FAIL surge.conf must use the full ChinaMax domain set as DIRECT" >&2
  failed=1
fi
if ! grep -Fqx "$surge_overseas_set" "$repo_dir/surge.conf"; then
  echo "FAIL surge.conf must use the full Global domain set through Overseas Fast" >&2
  failed=1
fi
if ! grep -Fqx "$shadowrocket_domestic_set" "$repo_dir/shadowrocket.conf"; then
  echo "FAIL shadowrocket.conf must use Loyalsoldier direct rules" >&2
  failed=1
fi
if ! grep -Fqx "$shadowrocket_overseas_set" "$repo_dir/shadowrocket.conf"; then
  echo "FAIL shadowrocket.conf must use Loyalsoldier proxy rules through Overseas Fast" >&2
  failed=1
fi

for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  proxy_extra='RULE-SET,https://raw.githubusercontent.com/KaylaONeal/surge-config/main/rules/proxy-extra.list,CF Edge Auto'
  proxy_extra_line=$(grep -nF "$proxy_extra" "$profile" | head -1 | cut -d: -f1)
  first_broad_direct_line=$(grep -nE 'ChinaMax/ChinaMax_Domain\.list,DIRECT|Loyalsoldier/surge-rules/release/ruleset/direct\.txt,DIRECT' "$profile" | head -1 | cut -d: -f1)
  first_broad_proxy_line=$(grep -nE 'Global/Global_Domain\.list,Overseas Fast|Loyalsoldier/surge-rules/release/ruleset/proxy\.txt,Overseas Fast' "$profile" | head -1 | cut -d: -f1)
  core_ai_line=$(grep -nF 'DOMAIN-SUFFIX,openai.com,AI' "$profile" | head -1 | cut -d: -f1)
  core_google_line=$(grep -nF 'DOMAIN-SUFFIX,google.com,US Backup' "$profile" | head -1 | cut -d: -f1)
  if [[ -z "$proxy_extra_line" || -z "$first_broad_direct_line" || -z "$first_broad_proxy_line" ||
        -z "$core_ai_line" || -z "$core_google_line" ||
        "$core_ai_line" -ge "$first_broad_direct_line" ||
        "$core_google_line" -ge "$first_broad_direct_line" ||
        "$proxy_extra_line" -ge "$first_broad_direct_line" ||
        "$first_broad_direct_line" -ge "$first_broad_proxy_line" ]]; then
    echo "FAIL $profile policy priority must be core AI/Google, proxy-extra, domestic, overseas" >&2
    failed=1
  fi
done

# Avoid loading two almost-identical 100k/30k rule sets in the same client.
if grep -Fq 'Loyalsoldier/surge-rules/release/ruleset/direct.txt' "$repo_dir/surge.conf" ||
   grep -Fq 'Loyalsoldier/surge-rules/release/ruleset/proxy.txt' "$repo_dir/surge.conf"; then
  echo "FAIL surge.conf must not duplicate Blackmatrix broad sets with Loyalsoldier" >&2
  failed=1
fi
if grep -Fq 'ChinaMax/ChinaMax_Domain.list' "$repo_dir/shadowrocket.conf" ||
   grep -Fq 'Global/Global_Domain.list' "$repo_dir/shadowrocket.conf"; then
  echo "FAIL shadowrocket.conf must not duplicate Loyalsoldier broad sets with Blackmatrix" >&2
  failed=1
fi

# Common non-crypto overseas services use Overseas Fast (UX Only -> CF Edge fallback),
# while media/social/mail use Google VPN First (UX Only -> Google VPN -> CF Edge fallback).
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  for service in Telegram Global; do
    expected="RULE-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/$service/$service.list,Overseas Fast"
    if ! grep -Fqx "$expected" "$profile"; then
      echo "FAIL $profile must route $service through Overseas Fast" >&2
      failed=1
    fi
  done

  for domain in telegram.org t.me; do
    if ! grep -Fqx "DOMAIN-SUFFIX,$domain,Overseas Fast" "$profile"; then
      echo "FAIL $profile missing inline Overseas Fast rule for $domain" >&2
      failed=1
    fi
  done

  for service in Twitter TikTok Netflix Spotify; do
    expected="RULE-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/$service/$service.list,Google VPN First"
    if ! grep -Fqx "$expected" "$profile"; then
      echo "FAIL $profile must route $service through Google VPN First" >&2
      failed=1
    fi
  done

  for domain in gmail.com x.com twitter.com twimg.com tiktok.com reddit.com; do
    if ! grep -Fqx "DOMAIN-SUFFIX,$domain,Google VPN First" "$profile"; then
      echo "FAIL $profile missing inline Google VPN First rule for $domain" >&2
      failed=1
    fi
  done
  if ! grep -Fqx "DOMAIN,mail.google.com,Google VPN First" "$profile"; then
    echo "FAIL $profile missing inline Google VPN First rule for mail.google.com" >&2
    failed=1
  fi

  google_rule='RULE-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/Google/Google.list,US Backup'
  if ! grep -Fqx "$google_rule" "$profile"; then
    echo "FAIL $profile Google must use US Backup (UX primary -> us2611 standby)" >&2
    failed=1
  fi
  for domain in google.com googleapis.com gstatic.com googleusercontent.com; do
    if ! grep -Fqx "DOMAIN-SUFFIX,$domain,US Backup" "$profile"; then
      echo "FAIL $profile missing inline US Backup rule for $domain" >&2
      failed=1
    fi
  done
done


# Domestic fast path: core CN domains must match by domain before any overseas
# rule set, otherwise they only match through GEOIP,CN and pay a DNS round trip.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  first_overseas_line=$(grep -n 'Surge/Gemini/Gemini.list\|Surge/Telegram/Telegram.list' "$profile" | head -1 | cut -d: -f1)
  for domain in \
    qq.com weixin.qq.com wechat.com taobao.com tmall.com goofish.com \
    alipay.com jd.com meituan.com douyin.com bilibili.com xiaohongshu.com \
    pinduoduo.com weibo.com baidu.com; do
    rule_line=$(grep -n "^DOMAIN-SUFFIX,${domain//./\\.},DIRECT$" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$rule_line" || -z "$first_overseas_line" || "$rule_line" -ge "$first_overseas_line" ]]; then
      echo "FAIL $profile missing domestic fast-path rule before overseas sets: $domain" >&2
      failed=1
    fi
  done
done

# Dedicated domestic lists must be direct and precede the first overseas set.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  first_overseas_line=$(grep -n 'Surge/Telegram/Telegram.list' "$profile" | head -1 | cut -d: -f1)
  for service in WeChat DiDi; do
    rule="RULE-SET,https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/$service/$service.list,DIRECT"
    rule_line=$(grep -nF "$rule" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$rule_line" || -z "$first_overseas_line" || "$rule_line" -ge "$first_overseas_line" ]]; then
      echo "FAIL $profile $service DIRECT rule missing or follows overseas rules" >&2
      failed=1
    fi
  done
done

# Encrypted DNS answers NXDOMAIN for company intranet names.
if grep -Eq '^encrypted-dns-server[[:space:]]*=' "$repo_dir/shadowrocket.conf"; then
  echo "FAIL shadowrocket.conf encrypted DNS can break company DNS" >&2
  failed=1
fi

for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  if ! grep -Fq 'corp.kuaishou.com = server:syslib' "$profile"; then
    echo "FAIL $profile missing system-DNS host mapping for company domains" >&2
    failed=1
  fi
done

for broad_domain in auth0.com stripe.com sentry.io intercom.io segment.io statsigapi.net; do
  if grep -Eq "^DOMAIN-SUFFIX,${broad_domain//./\\.}$" "$repo_dir/rules/ai-extra.list"; then
    echo "FAIL AI rules contain broad shared-vendor domain: $broad_domain" >&2
    failed=1
  fi
done

# Company domains must resolve via system DNS and real IPs (never Fake-IP or Shadowrocket-only keys).
surge_profile="$repo_dir/surge.conf"
if grep -Eq '^(bypass-system|bypass-tun|bypass-dns)[[:space:]]*=' "$surge_profile"; then
  echo "FAIL $surge_profile contains invalid Shadowrocket-only keys (use tun-excluded-routes / always-real-ip)" >&2
  failed=1
fi

if ! grep -Eq '^dns-server[[:space:]]*=.*\bsystem\b' "$surge_profile"; then
  echo "FAIL $surge_profile dns-server must include system for unlisted corporate intranet names" >&2
  failed=1
fi

if ! grep -Eq '^tun-excluded-routes[[:space:]]*=' "$surge_profile" ||
   grep -Eq '^tun-excluded-routes[[:space:]]*=.*100\.64\.0\.0/10' "$surge_profile"; then
  echo "FAIL $surge_profile tun-excluded-routes must exclude RFC1918 LAN and keep 100.64.0.0/10 for native Tailscale" >&2
  failed=1
fi

company_domains=(
  corp.kuaishou.com kuaishou.com gifshow.com kuaishoupay.com
  kwimgs.com ssrcdn.com kwaitalk.com
  qingque.cn qingque.co kuaishouzt.com kwaizt.com kwaim.com yximgs.com kwaicdn.com
)

real_ip_line=$(grep -E '^always-real-ip[[:space:]]*=' "$surge_profile" | head -1)
for dom in "${company_domains[@]}"; do
  if ! grep -Fq "*.$dom" <<<"$real_ip_line"; then
    echo "FAIL $surge_profile always-real-ip missing *.$dom" >&2
    failed=1
  fi
  for host in "$dom = server:syslib" "*.$dom = server:syslib"; do
    if ! grep -Fqx "$host" "$surge_profile"; then
      echo "FAIL $surge_profile missing system-DNS host mapping: $host" >&2
      failed=1
    fi
  done
done

if grep -Eq '^(encrypted-dns-server|encrypted-dns-follow-outbound-mode|hijack-dns)[[:space:]]*=' "$surge_profile"; then
  echo "FAIL $surge_profile public/encrypted DNS interception can break company DNS" >&2
  failed=1
fi

if grep -Eq '^DOMAIN-SUFFIX,((corp\.)?kuaishou\.com|kuaishoupay\.com|futuesop\.com|apple\.com|qq\.com|wechat\.com|weixin\.qq\.com)$' "$repo_dir/rules/direct-extra.list"; then
  echo "FAIL direct-extra.list must not shadow Futu, Apple, AdBlock, or inline company rules" >&2
  failed=1
fi

worker_source="$repo_dir/cloudflare/config-service/src/worker.js"
if grep -Fq 'cacheEverything: true' "$worker_source" || ! grep -Fq 'cache: "no-store"' "$worker_source"; then
  echo "FAIL config service template fetch must bypass stale edge caches" >&2
  failed=1
fi

# Inline work rules are required before the first remote RULE-SET so a failed or
# conflicting provider cannot send intranet traffic to FINAL/Fallback.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  first_remote_line=$(grep -n '^RULE-SET,https://' "$profile" | head -1 | cut -d: -f1)
  for rule in \
    'DOMAIN,adlp.corp.kuaishou.com,REJECT' \
    'DOMAIN,kepm.corp.kuaishou.com,REJECT'; do
    rule_line=$(grep -nF "$rule" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$rule_line" || -z "$first_remote_line" || "$rule_line" -ge "$first_remote_line" ]]; then
      echo "FAIL $profile company reject rule is missing or follows a remote RULE-SET: $rule" >&2
      failed=1
    fi
  done
  for dom in "${company_domains[@]}"; do
    rule="DOMAIN-SUFFIX,$dom,DIRECT"
    rule_line=$(grep -nF "$rule" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$rule_line" || -z "$first_remote_line" || "$rule_line" -ge "$first_remote_line" ]]; then
      echo "FAIL $profile company rule is missing or follows a remote RULE-SET: $rule" >&2
      failed=1
    fi
  done

  adlp_line=$(grep -nF 'DOMAIN,adlp.corp.kuaishou.com,REJECT' "$profile" | head -1 | cut -d: -f1)
  kepm_line=$(grep -nF 'DOMAIN,kepm.corp.kuaishou.com,REJECT' "$profile" | head -1 | cut -d: -f1)
  corp_line=$(grep -nF 'DOMAIN-SUFFIX,corp.kuaishou.com,DIRECT' "$profile" | head -1 | cut -d: -f1)
  if [[ -z "$adlp_line" || -z "$kepm_line" || -z "$corp_line" || "$adlp_line" -ge "$corp_line" || "$kepm_line" -ge "$corp_line" ]]; then
    echo "FAIL $profile explicit company rejects must precede corp DIRECT" >&2
    failed=1
  fi
done

# IBKR public domains in upstream Global.list would use Proxy/JP, while TWS
# overseas gateways (*.ibllc.com) are absent upstream and fall through to
# DIRECT. Both clients now pin IBKR to US Backup (UX primary -> us2611 standby); preserve mainland direct.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  ibkr_policy='US Backup'
  ibkr_rule="RULE-SET,https://raw.githubusercontent.com/KaylaONeal/surge-config/main/rules/ibkr.list,$ibkr_policy"
  ibkr_line=$(grep -nF "$ibkr_rule" "$profile" | head -1 | cut -d: -f1)
  global_line=$(grep -n 'ios_rule_script/master/rule/Surge/Global/Global.list,Overseas Fast' "$profile" | head -1 | cut -d: -f1)
  mainland_line=$(grep -nF 'DOMAIN-SUFFIX,ibllc.com.cn,DIRECT' "$profile" | head -1 | cut -d: -f1)

  if [[ -z "$ibkr_line" || -z "$global_line" || "$ibkr_line" -ge "$global_line" ]]; then
    echo "FAIL $profile IBKR expected egress rule missing or follows Global.list" >&2
    failed=1
  fi
  if [[ -z "$mainland_line" || -z "$ibkr_line" || "$mainland_line" -ge "$ibkr_line" ]]; then
    echo "FAIL $profile IBKR mainland DIRECT rule must precede overseas rule" >&2
    failed=1
  fi
done

for required_ibkr_rule in \
  'DOMAIN-SUFFIX,ibllc.com' \
  'DOMAIN-SUFFIX,ibkr.com' \
  'DOMAIN-SUFFIX,interactivebrokers.com'; do
  if ! grep -Fxq "$required_ibkr_rule" "$repo_dir/rules/ibkr.list"; then
    echo "FAIL rules/ibkr.list missing $required_ibkr_rule" >&2
    failed=1
  fi
done

if grep -Fqx 'DOMAIN-SUFFIX,ibllc.com.cn' "$repo_dir/rules/ibkr.list"; then
  echo "FAIL rules/ibkr.list must not proxy mainland trading gateway" >&2
  failed=1
fi

# Gemini/AI Studio are geo-gated: they must leave from the pinned UX AI egress,
# and their rules must precede the inline `google.com` rule -- Surge stops at the
# first match, so a Google-AI set placed after it never fires.
for profile in "$repo_dir/surge.conf" "$repo_dir/shadowrocket.conf"; do
  google_line=$(grep -n '^DOMAIN-SUFFIX,google\.com,' "$profile" | head -1 | cut -d: -f1)
  for domain in gemini.google.com aistudio.google.com bard.google.com \
    generativelanguage.googleapis.com makersuite.google.com; do
    rule_line=$(grep -n "^DOMAIN-SUFFIX,${domain//./\\.},AI$" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$rule_line" || -z "$google_line" || "$rule_line" -ge "$google_line" ]]; then
      echo "FAIL $profile $domain must route to AI before the google.com rule" >&2
      failed=1
    fi
  done
  for set_url in \
    "${repo_raw_prefix}rules/google-ai.list" \
    'https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/Gemini/Gemini.list' \
    'https://raw.githubusercontent.com/blackmatrix7/ios_rule_script/master/rule/Surge/BardAI/BardAI.list'; do
    set_line=$(grep -nF "RULE-SET,$set_url,AI" "$profile" | head -1 | cut -d: -f1)
    if [[ -z "$set_line" || -z "$google_line" || "$set_line" -ge "$google_line" ]]; then
      echo "FAIL $profile $set_url must route to AI before the google.com rule" >&2
      failed=1
    fi
  done
done

exit "$failed"

#!/usr/bin/env python3
"""Repeatable secret-safe network benchmark harness for mini Surge."""

import argparse
import concurrent.futures
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import urllib.request

PROXY_URL = "http://127.0.0.1:6152"
API_BASE = "http://127.0.0.1:6171"
CTRL_ADDR = "127.0.0.1:6170"
SURGE_CLI = Path("/Applications/Surge.app/Contents/Applications/surge-cli")

DL_GOOGLE_URL = "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg"
HETZNER_URL = "https://ash-speed.hetzner.com/100MB.bin"

PAGE_TARGETS = [
    ("github_api", "https://api.github.com/zen", {200}),
    ("x_com", "https://x.com/", {200, 301, 302}),
    ("tiktok_com", "https://www.tiktok.com/", {200, 301, 302}),
    ("youtube_204", "https://www.youtube.com/generate_204", {204}),
    ("telegram_core", "https://core.telegram.org/", {200, 301, 302}),
    ("notify_fallback", "https://notify.fallback.page/", {200, 301, 302, 401, 403, 404}),
]

INVARIANT_ROUTES = {
    "api.anthropic.com": "Claude",
    "claude.ai": "Claude",
    "api.binance.com": "Binance",
    "api.bybit.com": "Bybit",
    "api.gateio.ws": "Gate",
    "gamma-api.polymarket.com": "CF HKG Auto",
    "www.okx.com": "CF Edge Auto",
    "api.backpack.exchange": "CF Edge Auto",
    "morpho.org": "CF Edge Auto",
    "fapi.asterdex.com": "KR Auto",
}


def load_api_key() -> str:
    config_home = Path(os.environ.get("SURGE_CONFIG_HOME", Path.home() / ".config/surge-config"))
    cred_path = config_home / "credentials.env"
    for line in cred_path.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == "HTTP_API_KEY":
            key = v.strip().strip("\"'")
            if key:
                return key
    raise SystemExit("HTTP_API_KEY not found in credentials.env")


def curl_probe(url: str, *, byte_range: str | None = None, timeout: int = 20) -> dict:
    cmd = [
        "curl", "-sS", "-o", "/dev/null",
        "-x", PROXY_URL,
        "--max-time", str(timeout),
        "-A", "Mozilla/5.0",
        "-w", "%{http_code} %{time_appconnect} %{time_starttransfer} %{time_total} %{size_download} %{speed_download}",
    ]
    if byte_range:
        cmd.extend(["-r", byte_range])
    cmd.append(url)
    p = subprocess.run(cmd, capture_output=True, text=True)
    parts = p.stdout.strip().split()
    if len(parts) != 6:
        return {
            "ok": False, "code": 0, "tls_ms": 0.0, "ttfb_ms": 0.0,
            "total_ms": 0.0, "bytes": 0, "mbps": 0.0, "err": p.stderr.strip()[:120] or "parse_error",
        }
    code = int(parts[0])
    tls_ms = round(float(parts[1]) * 1000.0, 1)
    ttfb_ms = round(float(parts[2]) * 1000.0, 1)
    total_ms = round(float(parts[3]) * 1000.0, 1)
    nbytes = int(float(parts[4]))
    mbps = round(float(parts[5]) * 8.0 / 1e6, 2)
    err = p.stderr.strip()[:120] if p.returncode != 0 else None
    return {
        "ok": p.returncode == 0 and code > 0,
        "code": code,
        "tls_ms": tls_ms,
        "ttfb_ms": ttfb_ms,
        "total_ms": total_ms,
        "bytes": nbytes,
        "mbps": mbps,
        "err": err,
    }


def bench_single_stream(url: str, byte_range: str, min_bytes: int, runs: int, timeout: int = 25) -> dict:
    samples = []
    for _ in range(runs):
        r = curl_probe(url, byte_range=byte_range, timeout=timeout)
        r["valid"] = r["ok"] and r["code"] in (200, 206) and r["bytes"] >= min_bytes
        samples.append(r)
    valid_mbps = [s["mbps"] for s in samples if s["valid"]]
    valid_ttfb = [s["ttfb_ms"] for s in samples if s["valid"]]
    errors = sum(1 for s in samples if not s["valid"])
    return {
        "runs": runs,
        "errors": errors,
        "total_bytes": sum(s["bytes"] for s in samples),
        "median_mbps": round(statistics.median(valid_mbps), 2) if valid_mbps else 0.0,
        "min_mbps": min(valid_mbps) if valid_mbps else 0.0,
        "max_mbps": max(valid_mbps) if valid_mbps else 0.0,
        "median_ttfb_ms": round(statistics.median(valid_ttfb), 1) if valid_ttfb else 0.0,
        "samples": samples,
    }


def bench_parallel_4x(url: str, byte_range: str, min_bytes_per_stream: int, runs: int, timeout: int = 25) -> dict:
    samples = []
    for _ in range(runs):
        t0 = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(curl_probe, url, byte_range=byte_range, timeout=timeout) for _ in range(4)]
            res = [f.result() for f in futs]
        dt = time.monotonic() - t0
        nbytes = sum(r["bytes"] for r in res)
        valid = all(r["ok"] and r["code"] in (200, 206) and r["bytes"] >= min_bytes_per_stream for r in res)
        mbps = round(nbytes * 8.0 / dt / 1e6, 2) if dt > 0 else 0.0
        samples.append({
            "valid": valid,
            "bytes": nbytes,
            "elapsed_s": round(dt, 2),
            "mbps": mbps,
            "codes": [r["code"] for r in res],
            "errors": [r["err"] for r in res if r["err"]],
        })
    valid_mbps = [s["mbps"] for s in samples if s["valid"]]
    errors = sum(1 for s in samples if not s["valid"])
    return {
        "runs": runs,
        "errors": errors,
        "total_bytes": sum(s["bytes"] for s in samples),
        "median_mbps": round(statistics.median(valid_mbps), 2) if valid_mbps else 0.0,
        "min_mbps": min(valid_mbps) if valid_mbps else 0.0,
        "max_mbps": max(valid_mbps) if valid_mbps else 0.0,
        "samples": samples,
    }


def bench_page(url: str, ok_codes: set[int], runs: int) -> dict:
    samples = []
    for _ in range(runs):
        r = curl_probe(url, timeout=15)
        r["valid"] = r["ok"] and r["code"] in ok_codes
        samples.append(r)
    valid_total = [s["total_ms"] for s in samples if s["valid"]]
    valid_ttfb = [s["ttfb_ms"] for s in samples if s["valid"]]
    errors = sum(1 for s in samples if not s["valid"])
    codes = sorted({s["code"] for s in samples})
    return {
        "runs": runs,
        "errors": errors,
        "codes": codes,
        "total_bytes": sum(s["bytes"] for s in samples),
        "median_total_ms": round(statistics.median(valid_total), 1) if valid_total else 0.0,
        "min_total_ms": min(valid_total) if valid_total else 0.0,
        "max_total_ms": max(valid_total) if valid_total else 0.0,
        "median_ttfb_ms": round(statistics.median(valid_ttfb), 1) if valid_ttfb else 0.0,
        "samples": samples,
    }


def check_ux_trace(key: str) -> dict:
    js = r'''
const t0 = Date.now();
$httpClient.get({url: "https://www.cloudflare.com/cdn-cgi/trace", policy: "UX HY2 Direct", timeout: 10}, (err, resp, body) => {
  const trace = {};
  String(body || "").split("\n").forEach(l => {
    const i = l.indexOf("=");
    if (i > 0) trace[l.slice(0, i)] = l.slice(i + 1);
  });
  console.log(JSON.stringify({
    status: resp && resp.status,
    ms: Date.now() - t0,
    ip: trace.ip || null,
    loc: trace.loc || null,
    colo: trace.colo || null,
    err: err || null
  }));
  $done();
});
'''
    payload = json.dumps({"script_text": js, "mock_type": "generic", "timeout": 20}).encode()
    req = urllib.request.Request(
        f"{API_BASE}/v1/scripting/evaluate",
        data=payload,
        headers={"X-Key": key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        data = json.loads(r.read().decode())
    out = data.get("output", "")
    for line in out.splitlines():
        if "{" in line and '"ip"' in line:
            return json.loads(line[line.index("{"):])
    return {"err": "no_json_output", "raw": out[:300]}


def check_invariants(key: str) -> dict:
    results = {}
    all_ok = True
    for host, expected in INVARIANT_ROUTES.items():
        p = subprocess.run(
            [str(SURGE_CLI), "--remote", CTRL_ADDR, "--password-stdin", "rule", "match", host],
            input=(key + "\n").encode(),
            capture_output=True,
            timeout=15,
        )
        text = p.stdout.decode("utf-8", "replace").strip()
        ok = (p.returncode == 0) and (expected in text)
        if not ok:
            all_ok = False
        results[host] = {"expected": expected, "ok": ok, "matched": " ".join(text.splitlines())[:160]}
    return {"all_ok": all_ok, "routes": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--ux-only", action="store_true", help="Run only UX throughput, UX exit trace, and invariants")
    parser.add_argument("--out", type=Path, help="Optional JSON output path")
    args = parser.parse_args()

    key = load_api_key()
    load1, load5, load15 = os.getloadavg()
    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "runs": args.runs,
        "loadavg": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "ux_only": args.ux_only,
        "throughput": {},
        "pages": {},
        "ux_trace": check_ux_trace(key),
        "invariants": check_invariants(key),
    }

    report["throughput"]["dl_google_ux_1x"] = bench_single_stream(
        DL_GOOGLE_URL, "0-20971519", 20_000_000, args.runs, timeout=25
    )
    report["throughput"]["dl_google_ux_4x"] = bench_parallel_4x(
        DL_GOOGLE_URL, "0-15728639", 15_000_000, args.runs, timeout=25
    )

    if not args.ux_only:
        report["throughput"]["hetzner_general_1x"] = bench_single_stream(
            HETZNER_URL, "0-15728639", 15_000_000, args.runs, timeout=25
        )
        for name, url, ok_codes in PAGE_TARGETS:
            report["pages"][name] = bench_page(url, ok_codes, args.runs)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n")

    print(f"=== Benchmark summary (runs={args.runs}, loadavg={report['loadavg']}) ===")
    ux = report["ux_trace"]
    print(f"UX trace: ip={ux.get('ip')} loc={ux.get('loc')} colo={ux.get('colo')} ms={ux.get('ms')} err={ux.get('err')}")
    print(f"Invariants all_ok: {report['invariants']['all_ok']}")
    for host, info in report["invariants"]["routes"].items():
        if not info["ok"]:
            print(f"  INVARIANT FAIL {host}: expected={info['expected']} got={info['matched']}")

    print("\n--- Throughput ---")
    for name, st in report["throughput"].items():
        print(
            f"  {name:22s} median={st['median_mbps']:6.2f} Mbps  "
            f"range=[{st['min_mbps']:6.2f}, {st['max_mbps']:6.2f}]  "
            f"err={st['errors']}/{st['runs']}  bytes={st['total_bytes']}"
        )

    if report["pages"]:
        print("\n--- Pages / APIs ---")
        for name, st in report["pages"].items():
            print(
                f"  {name:22s} median={st['median_total_ms']:6.1f} ms  "
                f"range=[{st['min_total_ms']:6.1f}, {st['max_total_ms']:6.1f}]  "
                f"ttfb={st['median_ttfb_ms']:6.1f} ms  codes={st['codes']}  err={st['errors']}/{st['runs']}"
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())

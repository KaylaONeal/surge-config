#!/usr/bin/env python3
"""Secret-safe helper for inspecting and controlling phone Surge over LAN."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

DEFAULT_HOST = "192.168.50.18"
DEFAULT_CTRL_PORT = 6170
DEFAULT_API_PORT = 6171
CLI = Path("/Applications/Surge.app/Contents/Applications/surge-cli")


def load_api_key():
    config_home = Path(os.environ.get("SURGE_CONFIG_HOME", Path.home() / ".config/surge-config"))
    cred_path = config_home / "credentials.env"
    if not cred_path.is_file():
        raise SystemExit(f"Missing credentials file: {cred_path}")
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


def run_cli(host, port, key, *args, timeout=30):
    if not CLI.is_file():
        raise SystemExit(f"surge-cli not found at {CLI}")
    proc = subprocess.run(
        [str(CLI), "--remote", f"{host}:{port}", "--password-stdin", *args],
        input=(key + "\n").encode("utf-8"),
        capture_output=True,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    return proc.returncode, out, err


def http_get(host, port, key, path, timeout=8):
    req = urllib.request.Request(f"http://{host}:{port}{path}", headers={"X-Key": key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Phone LAN IP (default: {DEFAULT_HOST})")
    parser.add_argument("--ctrl-port", type=int, default=DEFAULT_CTRL_PORT)
    parser.add_argument("--api-port", type=int, default=DEFAULT_API_PORT)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show Surge version, profile, mode, and uptime")
    sub.add_parser("summary", help="Show warnings, interfaces, Wi-Fi, and DNS settings")
    sub.add_parser("diagnostics", help="Run full network/DNS/proxy diagnostics")
    sub.add_parser("test", help="Run test-all-policies on the phone")

    p_logs = sub.add_parser("logs", help="Show recent engine log lines")
    p_logs.add_argument("--lines", type=int, default=200)
    p_logs.add_argument("--errors", action="store_true", help="Filter to WARNING/ERROR/NETWORK-ERROR")

    p_match = sub.add_parser("match", help="Test rule match for a domain or IP")
    p_match.add_argument("target")

    sub.add_parser("traffic", help="Show session connector traffic from HTTP API")
    sub.add_parser("rule-usage", help="Show rule hit counters")

    p_mode = sub.add_parser("mode", help="Get or set outbound mode")
    p_mode.add_argument("value", nargs="?", choices=("rule", "proxy", "direct"))

    sub.add_parser("reload", help="Reload active profile on the phone")

    p_probe = sub.add_parser("probe", help="Run HTTP HEAD probe through optional policy")
    p_probe.add_argument("url")
    p_probe.add_argument("policy", nargs="?")

    args = parser.parse_args()
    key = load_api_key()

    if args.cmd == "status":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "status")
    elif args.cmd == "summary":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "summary")
    elif args.cmd == "diagnostics":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "diagnostics", timeout=60)
    elif args.cmd == "test":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "test-all-policies", timeout=45)
    elif args.cmd == "logs":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "log", "file", str(args.lines))
        if args.errors and out:
            out = "\n".join(
                l for l in out.splitlines()
                if any(tag in l for tag in ("<WARNING>", "<ERROR>", "<NETWORK-ERROR>"))
            ) + "\n"
    elif args.cmd == "match":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "rule", "match", args.target)
    elif args.cmd == "traffic":
        data = http_get(args.host, args.api_port, key, "/v1/traffic")
        connectors = data.get("connector", {})
        for name, stats in sorted(connectors.items(), key=lambda kv: -(kv[1].get("in", 0) + kv[1].get("out", 0))):
            in_mb = stats.get("in", 0) / 1048576
            out_mb = stats.get("out", 0) / 1048576
            print(f"{name:24s} down={in_mb:8.2f} MB  up={out_mb:7.2f} MB")
        return 0
    elif args.cmd == "rule-usage":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "dump", "rule-usage")
    elif args.cmd == "mode":
        if args.value:
            rc, out, err = run_cli(args.host, args.ctrl_port, key, "mode", "set", args.value)
        else:
            rc, out, err = run_cli(args.host, args.ctrl_port, key, "mode", "get")
    elif args.cmd == "reload":
        rc, out, err = run_cli(args.host, args.ctrl_port, key, "reload")
    elif args.cmd == "probe":
        cmd = ["http", "probe", args.url]
        if args.policy:
            cmd.append(args.policy)
        rc, out, err = run_cli(args.host, args.ctrl_port, key, *cmd, timeout=25)
    else:
        raise SystemExit(2)

    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return rc


if __name__ == "__main__":
    sys.exit(main())

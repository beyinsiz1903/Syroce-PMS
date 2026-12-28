#!/usr/bin/env python3
"""Watch PMS endpoints, recover local services, and escalate sustained failures."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from manage import compose, read_settings
from ops_state import Incidents, SIGNALS, write_json


def config(path):
    if path.stat().st_mode & 0o077:
        raise ValueError("İzleme ayarlarına yalnız dosya sahibi erişebilmeli.")
    return json.loads(path.read_text())


def health(endpoint):
    url = endpoint["url"]
    address = urlsplit(url)
    if address.scheme != "https" and not (address.scheme == "http" and address.hostname == "127.0.0.1"):
        raise ValueError("İzleme adresi HTTPS veya yerel döngü olmalı.")
    command = ["curl", "--silent", "--show-error", "--noproxy", "*", "--max-time", "5", "--max-filesize", "8192",
               "--header", "Cache-Control: no-cache", "--write-out", "\n%{http_code}"]
    if endpoint.get("ca"):
        command.extend(("--cacert", endpoint["ca"]))
    if endpoint.get("loopback"):
        command.extend(("--resolve", f"{address.hostname}:{address.port or 443}:127.0.0.1"))
    if endpoint.get("host_header"):
        command.extend(("--header", f"Host: {endpoint['host_header']}"))
    result = subprocess.run(command + [url], capture_output=True, text=True, timeout=7, check=False)
    body, _, code = result.stdout.rpartition("\n")
    if code == "530" and re.search(r"\berror\s+(?:code\s*:\s*)?1033\b", body, re.I):
        return False, "Cloudflare 1033"
    if code == "200":
        try:
            if json.loads(body).get("status") == "ready":
                return True, "Hazır"
        except (AttributeError, ValueError):
            pass
        return False, "Hazır durumu doğrulanamadı"
    return False, f"HTTP {code}" if code not in ("", "000") else "Bağlantı kurulamadı"


def backup_status(backup, now):
    directory = Path(backup["directory"])
    latest = 0
    for entry in directory.glob("????-??-??T??????-??????.tar.age"):
        try:
            metadata = entry.stat()
            if entry.is_file() and metadata.st_size > 0:
                latest = max(latest, metadata.st_mtime)
        except FileNotFoundError:
            continue
    path = Path(backup["status_file"])
    if path.exists():
        status = json.loads(path.read_text())
        if status["status"] == "failed" and status["at"] > latest:
            return False, "Son yedekleme denemesi başarısız"
    if not latest:
        return False, "Şifreli arşiv bulunamadı"
    if now - latest > backup.get("max_age", 26 * 3600):
        return False, "Son yedek beklenen süreden eski"
    return True, "Son yedek " + datetime.fromtimestamp(latest, timezone.utc).isoformat(timespec="minutes")


def jobs_status(jobs, now):
    docker = ["docker", "--context", jobs["context"]]
    names = {"Zamanlayıcı": f"{jobs['project']}-beat-1", "İşçi": f"{jobs['project']}-worker-1"}
    result = subprocess.run(docker + ["inspect", "--format", "{{.State.Status}} {{.State.Health.Status}}", *names.values()],
                            capture_output=True, text=True, timeout=7, check=False)
    states = result.stdout.splitlines()
    if result.returncode or len(states) != len(names):
        return False, "Zamanlayıcı veya işçi bulunamadı"
    for name, state in zip(names, states):
        if state not in ("running healthy", "running starting"):
            return False, f"{name} çalışmıyor"
    # A hung scheduler still looks healthy, so also require recently finished work.
    logs = subprocess.run(docker + ["logs", "--timestamps", "--tail", "200", names["İşçi"]],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                          timeout=7, check=False)
    finished = [line.split(" ", 1)[0] for line in logs.stdout.splitlines() if "] succeeded in " in line]
    if logs.returncode or not finished:
        return False, "Tamamlanan iş kaydı bulunamadı"
    last = datetime.fromisoformat(re.sub(r"\.\d+", "", finished[-1]).replace("Z", "+00:00"))
    if now - last.timestamp() > jobs.get("max_age", 15 * 60):
        return False, "Bir süredir tamamlanan iş yok"
    return True, "Son iş " + last.isoformat(timespec="minutes")


def check_site(site, now):
    results = {}
    for kind in ("local", "public", "jobs", "backup"):
        if kind not in site:
            continue
        if kind in ("public", "jobs") and "local" in results and not results["local"][0]:
            continue
        try:
            if kind == "backup":
                results[kind] = backup_status(site[kind], now)
            elif kind == "jobs":
                results[kind] = jobs_status(site[kind], now)
            else:
                results[kind] = health(site[kind])
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            results[kind] = (False, "Kontrol tamamlanamadı")
    return results


def recovery(site, kind):
    options = site["repair"]
    if kind == "public" and options.get("launch_agent"):
        label = options["launch_agent"]
        if not re.fullmatch(r"com\.syroce\.[a-z0-9-]+\.tunnel", label):
            raise ValueError("Tünel servisi adı geçersiz.")
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{label}"], check=True, timeout=25)
        return
    file = Path(options["file"])
    settings = read_settings(file)
    if settings["COMPOSE_PROJECT_NAME"] != options["project"]:
        raise ValueError("İzleme projesiyle kurulum projesi eşleşmiyor.")
    env = os.environ.copy()
    if options.get("profile"):
        profile = options["profile"]
        if not settings["PILOT_PORT"] or options["context"] != f"colima-{profile}":
            raise ValueError("Pilot Docker bağlamı geçersiz.")
        env["DOCKER_CONTEXT"] = options["context"]
        status = subprocess.run(["colima", "status", "--profile", profile], capture_output=True, timeout=15, check=False)
        if status.returncode:
            subprocess.run(["colima", "start", "--profile", profile, "--activate=false"], check=True, timeout=180)
    command = compose(SimpleNamespace(file=file))
    if kind == "public" and settings["TUNNEL_TOKEN"]:
        subprocess.run(command + ["restart", "--timeout", "15", "tunnel"], env=env, check=True, timeout=50)
    elif kind == "local":
        subprocess.run(command + ["up", "-d", "--no-build", "--wait", "--wait-timeout", "120"],
                       env=env, check=True, timeout=145)
        if not health(site["local"])[0]:
            subprocess.run(command + ["restart", "--timeout", "15", "gateway"], env=env, check=True, timeout=50)


def notify_mac(site, event):
    command = ('on run argv\n display notification (item 2 of argv) '
               'with title "Syroce PMS" subtitle (item 1 of argv)\nend run')
    subprocess.run(["/usr/bin/osascript", "-e", command, site["name"], SIGNALS[event["kind"]]],
                   timeout=10, check=True, stdout=subprocess.DEVNULL)


def maintenance_path(settings, slug):
    if slug not in settings["sites"] or not re.fullmatch(r"[a-z0-9-]+", slug):
        raise ValueError("Tesis anahtarı geçersiz.")
    return Path(settings["state"]).parent / f"maintenance-{slug}.json"


def is_paused(settings, slug, now):
    path = maintenance_path(settings, slug)
    return path.exists() and json.loads(path.read_text())["until"] > now


def may_recover(site, kind, result, observations):
    options = site.get("repair", {})
    if kind == "local":
        return bool(options.get("file"))
    return (kind == "public" and observations.get("local", (False, ""))[0] and
            result[1] == "Cloudflare 1033" and bool(options.get("launch_agent") or options.get("file")))


def watch(settings, *, once=False):
    sites = settings["sites"]
    incidents = Incidents(settings["state"], hotel_after=settings.get("hotel_after", 90),
                          founder_after=settings.get("founder_after", 300), retry_after=settings.get("retry_after", 300))
    running = {}
    with ThreadPoolExecutor(max_workers=8) as probes, ThreadPoolExecutor(max_workers=1) as repairs:
        while True:
            now = time.time()
            for slug, future in list(running.items()):
                if future.done():
                    outcome = future.exception()
                    print(f"{slug} toparlanma işlemi {'tamamlandı' if outcome is None else 'başarısız'}", flush=True)
                    del running[slug]
            checks = {}
            for slug, site in sites.items():
                if is_paused(settings, slug, now):
                    incidents.maintenance(slug, now)
                else:
                    checks[slug] = probes.submit(check_site, site, now)
            for slug, future in checks.items():
                observations = future.result()
                site = sites[slug]
                for kind in ("public", "jobs"):
                    if kind in site and kind not in observations:
                        incidents.data["checks"][f"{slug}:{kind}"] = {
                            "ok": None, "detail": "Yerel PMS hazır olduğunda tekrar kontrol edilecek", "at": now,
                        }
                for kind, result in observations.items():
                    incidents.observe(slug, kind, result, now)
                    if (not result[0] and not running and
                            incidents.may_repair(slug, kind, now) and may_recover(site, kind, result, observations)):
                        incidents.attempt(slug, kind, now)
                        running[slug] = repairs.submit(recovery, site, kind)
                        print(f"{slug} {kind} toparlanma başlatıldı", flush=True)
            events = incidents.escalate(now)
            incidents.save(now)
            for event in events:
                print(f"Kurucu uyarısı {event['site']} {event['kind']}", flush=True)
                if settings.get("mac_notifications"):
                    try:
                        notify_mac(sites[event["site"]], event)
                    except (OSError, subprocess.SubprocessError):
                        print("Mac bildirimi gösterilemedi. Olay panelde kayıtlı.", flush=True)
            if once:
                return
            time.sleep(settings.get("interval", 15))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--maintenance", nargs=2, metavar=("SITE", "MINUTES"))
    args = parser.parse_args()
    settings = config(args.config)
    if args.maintenance:
        slug, duration = args.maintenance
        minutes = int(duration)
        if not 0 <= minutes <= 1440:
            parser.error("Bakım süresi 0–1440 dakika olmalı.")
        write_json(maintenance_path(settings, slug), {"until": time.time() + minutes * 60})
        return
    with Path(settings["state"]).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        watch(settings, once=args.once)


if __name__ == "__main__":
    main()

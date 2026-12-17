#!/usr/bin/env python3
"""Local macOS release controller. Only an inactive API slot is started."""

import argparse
import fcntl
import importlib.util
import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from email import message_from_bytes
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

HTTP = build_opener(ProxyHandler({}))
DOMAIN = f"gui/{os.getuid()}"
SCRIPT = Path(__file__).with_name("start-api.sh")
ARCHIVE = re.compile(r"^[0-9a-f]{40}$")
LEGACY_GUIDE_HANDLER = (
    '\t\t\t@publicGuides path /en/hotel-pms /en/hotel-pms/* /otel-programi/*\n'
    '\t\t\thandle @publicGuides {\n'
    '\t\t\t\theader Cache-Control "no-store"\n'
    '\t\t\t\ttry_files {path}index.html {path}/index.html =404\n'
    '\t\t\t\tfile_server\n'
    '\t\t\t}'
)
PUBLIC_CONTENT_HANDLER = """
			@agencyAccountPages path_regexp agencyAccountPages ^/(acente-girisi|agency-portal|agency-activate|agency-recover)/?$
			header @agencyAccountPages X-Robots-Tag "noindex"

			@privacyAlias path /privacy-policy/ /privacy-policy.html /gizlilik /gizlilik/
			redir @privacyAlias /privacy-policy{?query} 308

			@privacyPolicy path /privacy-policy
			handle @privacyPolicy {
				header Cache-Control "no-store"
				try_files /privacy-policy.html /index.html
				file_server
			}

			@crawlerGuide path /llms.txt
			handle @crawlerGuide {
				file_server
			}

			@guideIndex {
				path_regexp guideIndex ^(/(?:otel-programi/.+|en/hotel-pms(?:/.+)?)/)index[.]html$
				file {path}
			}
			redir @guideIndex {re.guideIndex.1}{?query} 308

			@publicGuides path /en/hotel-pms /en/hotel-pms/* /otel-programi/*
			handle @publicGuides {
				header Cache-Control "no-store"
				file_server
			}""".lstrip("\n")


def render_public_content_gateway(original):
    if PUBLIC_CONTENT_HANDLER in original:
        return original
    if original.count(LEGACY_GUIDE_HANDLER) != 1:
        raise ValueError("The installed public pages handler differs from the known configuration")
    return original.replace(LEGACY_GUIDE_HANDLER, PUBLIC_CONTENT_HANDLER)


def write_atomic(destination, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        name = Path(temporary.name)
        try:
            os.fchmod(temporary.fileno(), mode)
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(name, destination)
        finally:
            name.unlink(missing_ok=True)


def write_json(path, value):
    write_atomic(path, json.dumps(value, indent=2).encode() + b"\n")


def link_atomic(destination, target):
    temporary = destination.with_name(f".{destination.name}-{os.getpid()}")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    try:
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def stage_web(build, previous, target):
    target.mkdir()
    # Clone retained browser assets first. The new build takes precedence for
    # both content hashes and fixed names such as the service worker's scripts.
    for directory in ("js", "assets"):
        if (previous / directory).is_dir():
            run("/bin/cp", "-cPR", str(previous / directory), str(target / directory))
    run("/bin/cp", "-cPR", f"{build}/.", str(target))


def reuse_bytecode(previous, target, changed_sources):
    """Reuse trusted import caches from the previous immutable release."""
    count = 0
    device = target.stat().st_dev
    for directory in previous.rglob("__pycache__"):
        for cache in directory.glob("*.pyc"):
            try:
                source = Path(importlib.util.source_from_cache(str(cache)))
            except ValueError:
                continue
            relative = source.relative_to(previous)
            staged_source = target / relative
            if relative in changed_sources or not staged_source.is_file() or not source.is_file():
                continue
            staged_cache = target / cache.relative_to(previous)
            staged_cache.parent.mkdir(exist_ok=True)
            # CPython checks the cached source's mtime and size (or hash). The
            # two Git trees have identical contents at this source path.
            os.utime(staged_source, ns=(staged_source.stat().st_atime_ns, source.stat().st_mtime_ns))
            if cache.stat().st_dev == device:
                os.link(cache, staged_cache)
            else:
                shutil.copy2(cache, staged_cache)
            count += 1
    return count


def service_pid(label):
    result = subprocess.run(
        ["/bin/launchctl", "print", f"{DOMAIN}/{label}"], capture_output=True, text=True, timeout=10,
    )
    match = re.search(r"^\s*pid = (\d+)", result.stdout, re.M)
    return int(match[1]) if match else None


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def request(base, path, headers=None):
    if base.startswith("https://"):
        # Use the same system trust store and HTTP client as the Mac's
        # public monitoring. Local readiness stays on the isolated HTTP port.
        options = ["/usr/bin/curl", "--noproxy", "*", "--proto", "=https",
                   "--fail", "--silent", "--show-error", "--max-time", "5",
                   "--dump-header", "-", base + path]
        result = subprocess.run(options, capture_output=True, timeout=7)
        if result.returncode:
            raise OSError(result.stderr.decode(errors="replace")[:200])
        head, body = result.stdout.split(b"\r\n\r\n", 1)
        return message_from_bytes(head.split(b"\r\n", 1)[1]), body
    with HTTP.open(Request(base + path, headers=headers or {}), timeout=4) as response:
        return response.headers, response.read()


def wait_for(check, timeout, description):
    deadline = time.monotonic() + timeout
    error = None
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except (OSError, ValueError) as exc:
            error = exc
        time.sleep(0.4)
    raise RuntimeError(f"{description} timed out" + (f" ({error})" if error else ""))


def render_gateway(original, root, old_port, new_port, legacy_web):
    """Preserve the current site's routes and choose the release per request."""
    slot_a, slot_b = root / "web-a", root / "web-b"
    if any(c in str(root) + str(legacy_web) for c in ('"', "\n", "\r", "\\")):
        raise ValueError("Caddy paths contain unsupported characters")
    # Caddy paths are local and private. File selection is an atomic rename,
    # and does not reload the reverse proxy on subsequent releases.
    matcher = (
        '\t@pmsAlternate file {\n'
        f'\t\troot "{root}"\n'
        '\t\ttry_files active-b\n'
        '\t}\n\n'
    )
    old_proxy = f"\t\treverse_proxy 127.0.0.1:{old_port} {{\n\t\t\theader_up X-Forwarded-Proto https\n\t\t}}"
    if original.count(old_proxy) != 1:
        raise ValueError("The original Caddy proxy did not match the known single-slot configuration")
    proxy = matcher + (
        '\t@backend path /api /api/* /ws /ws/* /health /health/* /uploads /uploads/*\n'
        '\thandle @backend {\n'
        '\t\troute {\n'
        '\t\t\theader X-Syroce-Deployment-Gateway slots\n'
        f'\t\t\treverse_proxy @pmsAlternate 127.0.0.1:{new_port} {{\n'
        '\t\t\t\theader_up X-Forwarded-Proto https\n'
        '\t\t\t\theader_down -X-Syroce-In-Flight-HTTP\n'
        '\t\t\t\ttransport http {\n\t\t\t\t\tkeepalive 3s\n\t\t\t\t}\n'
        '\t\t\t}\n'
        f'\t\t\treverse_proxy 127.0.0.1:{old_port} {{\n'
        '\t\t\t\theader_up X-Forwarded-Proto https\n'
        '\t\t\t\theader_down -X-Syroce-In-Flight-HTTP\n'
        '\t\t\t\ttransport http {\n\t\t\t\t\tkeepalive 3s\n\t\t\t\t}\n'
        '\t\t\t}\n'
        '\t\t}\n\t}'
    )
    old_route = (
        '\t@backend path /api /api/* /ws /ws/* /health /health/* /uploads /uploads/*\n'
        '\thandle @backend {\n' + old_proxy + '\n\t}'
    )
    if original.count(old_route) != 1:
        raise ValueError("The original Caddy backend route has been edited")
    old_web = f'\thandle {{\n\t\troot * "{legacy_web}"\n'
    if original.count(old_web) != 1:
        raise ValueError("The original Caddy static root did not match")
    top, static = original.replace(old_route, proxy).split(old_web, 1)
    body, end = static.rsplit("\n\t}\n}", 1)
    body = "\n".join("\t" + line if line else "" for line in body.splitlines())
    return (
        top + '\thandle {\n\t\troute {\n'
        f'\t\t\troot @pmsAlternate "{slot_b}"\n\t\t\troot * "{slot_a}"\n'
        + body + "\n\t\t}\n\t}\n}" + end
    )


@contextmanager
def deployment_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "operations.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another deployment is already running") from exc
        yield


class Release:
    def __init__(self, settings):
        self.config = json.loads(settings.read_text())
        self.root = Path(self.config["state"]).resolve()
        self.gateway = Path(self.config["caddyfile"])
        self.active_file = self.root / "active-b"
        self.pending_file = self.root / "pending.json"
        self.ports = {"a": int(self.config["api_a"]), "b": int(self.config["api_b"])}
        self.gateway_headers = {"Host": self.config["host"], "X-Forwarded-Proto": "https"}

    @property
    def active(self):
        return "b" if self.active_file.exists() else "a"

    def slot_file(self, slot):
        return self.root / f"slot-{slot}.json"

    def local_api(self, slot):
        return f"http://127.0.0.1:{self.ports[slot]}"

    def ready(self, base, headers=None, revision=None, workers=None):
        actual, body = request(base, "/health/ready", headers)
        return (
            json.loads(body).get("status") == "ready"
            and (revision is None or actual.get("X-Syroce-Release") == revision)
            and (workers is None or actual.get("X-Syroce-Workers") == workers)
        )

    def setup(self):
        if (self.root / "Caddyfile.original").exists():
            if not self.slot_file("a").exists() or "@pmsAlternate file" not in self.gateway.read_text():
                raise RuntimeError("Gateway setup is partial; inspect the saved Caddyfile before retrying")
            return
        if not self.ready(self.local_api("a")) or not service_pid(self.config["legacy_label"]):
            raise RuntimeError("Existing PMS API is not ready")
        old = self.gateway.read_bytes()
        legacy_web = Path(self.config["legacy_web"])
        gateway = render_gateway(old.decode(), self.root, self.ports["a"], self.ports["b"], legacy_web)
        config_temp = self.root / "Caddyfile.verify"
        write_atomic(config_temp, gateway.encode())
        run(self.config["caddy"], "validate", "--config", str(config_temp), "--adapter", "caddyfile")
        pid = service_pid(self.config["web_label"])
        if not pid:
            raise RuntimeError("Existing Caddy service not found")
        web_copy = legacy_web / "index.html"
        before = request(self.config["gateway_origin"], "/auth", self.gateway_headers)[1]
        if before != web_copy.read_bytes():
            raise RuntimeError("Existing gateway does not serve the configured web build")
        link_atomic(self.root / "web-a", legacy_web)
        link_atomic(self.root / "web-b", legacy_web)
        write_json(self.slot_file("a"), {
            "label": self.config["legacy_label"], "revision": self.config["legacy_revision"],
        })
        write_atomic(self.root / "Caddyfile.original", old)
        try:
            write_atomic(self.gateway, gateway.encode(), self.gateway.stat().st_mode & 0o777)
            os.kill(pid, signal.SIGUSR1)
            # Verify the new config actually consumed the private file marker
            # without routing production traffic to an unstarted listener.
            def reloaded():
                return (
                    service_pid(self.config["web_label"]) == pid
                    and self.ready(self.config["gateway_origin"], self.gateway_headers)
                    and request(self.config["gateway_origin"], "/auth", self.gateway_headers)[1] == before
                    and self.gateway_reload_confirmed(pid)
                )

            wait_for(reloaded, 20, "Graceful gateway setup")
        except BaseException:
            write_atomic(self.gateway, old, self.gateway.stat().st_mode & 0o777)
            if service_pid(self.config["web_label"]) == pid:
                os.kill(pid, signal.SIGUSR1)
            (self.root / "Caddyfile.original").unlink()
            self.slot_file("a").unlink()
            raise

    def gateway_reload_confirmed(self, pid):
        headers, _ = request(self.config["gateway_origin"], "/health/ready", self.gateway_headers)
        return headers.get("X-Syroce-Deployment-Gateway") == "slots" and service_pid(self.config["web_label"]) == pid

    def public_content_routes(self):
        old = self.gateway.read_bytes()
        updated = render_public_content_gateway(old.decode()).encode()
        if updated == old:
            return
        pid = service_pid(self.config["web_label"])
        if not pid or not self.gateway_reload_confirmed(pid):
            raise RuntimeError("The active release gateway could not be verified")
        staged = self.root / "Caddyfile.public-content.verify"
        write_atomic(staged, updated)
        run(self.config["caddy"], "validate", "--config", str(staged), "--adapter", "caddyfile")

        def rules_loaded():
            if not self.gateway_reload_confirmed(pid):
                return False
            result = subprocess.run(
                ["/usr/bin/curl", "--noproxy", "*", "--silent", "--show-error", "--max-time", "4",
                 "--header", f'Host: {self.config["host"]}', "--header", "X-Forwarded-Proto: https",
                 "--output", "/dev/null", "--write-out", "%{http_code}",
                 self.config["gateway_origin"] + "/gizlilik"],
                capture_output=True, text=True, timeout=6,
            )
            return result.returncode == 0 and result.stdout == "308"

        mode = self.gateway.stat().st_mode & 0o777
        write_atomic(self.root / "Caddyfile.before-public-content", old)
        try:
            write_atomic(self.gateway, updated, mode)
            os.kill(pid, signal.SIGUSR1)
            wait_for(rules_loaded, 20, "Public content routes")
        except BaseException:
            write_atomic(self.gateway, old, mode)
            if service_pid(self.config["web_label"]) == pid:
                os.kill(pid, signal.SIGUSR1)
            raise
        print("Canonical public content routes verified on the existing gateway.")

    def select(self, slot):
        if slot == "b":
            write_atomic(self.active_file, b"b\n")
        else:
            self.active_file.unlink(missing_ok=True)

    def verify_public(self, slot, revision=None):
        expected_html = (self.root / f"web-{slot}" / "index.html").read_bytes()
        public = self.config.get("public_origin")
        local = self.config["gateway_origin"]
        headers = request(local, "/health/ready", self.gateway_headers)[0]
        return (
            headers.get("X-Syroce-Deployment-Gateway") == "slots"
            and self.ready(local, self.gateway_headers, revision)
            and request(local, "/auth", self.gateway_headers)[1] == expected_html
            and (not public or (
                self.ready(public, revision=revision) and request(public, "/auth")[1] == expected_html
            ))
        )

    def prepare(self, checkout, build, revision, compatible_migrations=False, interpreter=None):
        if not self.slot_file("a").exists() or not self.gateway_reload_confirmed(service_pid(self.config["web_label"])):
            raise RuntimeError("Set up the no-restart gateway before deploying")
        if self.pending_file.exists():
            raise RuntimeError("Another release awaits finish or rollback")
        if not ARCHIVE.fullmatch(revision):
            raise ValueError("Use the full checked commit SHA")
        checked_out = subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True, timeout=10,
        ).strip()
        if checked_out != revision:
            raise ValueError("The checkout does not match the release SHA")
        previous, candidate = self.active, "a" if self.active == "b" else "b"
        old_slot = json.loads(self.slot_file(previous).read_text())
        if not self.verify_public(previous, old_slot.get("managed_revision")):
            raise RuntimeError("Current release is not healthy")
        if port_open(self.ports[candidate]):
            raise RuntimeError("Inactive API port is in use")
        if not compatible_migrations:
            comparison = subprocess.run(
                ["git", "-C", str(checkout), "diff", "--quiet", old_slot["revision"], revision, "--",
                 "backend/bootstrap/migrations"], timeout=20, check=False,
            )
            if comparison.returncode:
                raise RuntimeError("Review changed database migrations for mixed-version compatibility before deploying")
        for page in ("index.html", "home.html"):
            if not (build / page).is_file():
                raise RuntimeError(f"Build is missing {page}")
        source_started = time.monotonic()
        release_dir = Path(tempfile.mkdtemp(prefix=f"{revision[:12]}-", dir=self.releases()))
        archive = release_dir / "source.tar"
        run("git", "-C", str(checkout), "archive", "--format=tar", f"--output={archive}", revision, "backend")
        run("/usr/bin/tar", "-xf", str(archive), "-C", str(release_dir))
        archive.unlink()
        python = str(interpreter.resolve()) if interpreter else self.config["python"]
        cached = 0
        if old_slot.get("directory") and old_slot.get("python") == python:
            changes = subprocess.check_output(
                ["git", "-C", str(checkout), "diff", "--no-renames", "--name-only", "-z",
                 old_slot["revision"], revision, "--", "backend"], timeout=20,
            )
            changed_sources = {Path(os.fsdecode(name)).relative_to("backend") for name in changes.split(b"\0") if name}
            cached = reuse_bytecode(Path(old_slot["directory"]) / "backend", release_dir / "backend", changed_sources)
        print(f"API files prepared in {time.monotonic() - source_started:.1f}s ({cached} import caches reused).", flush=True)

        web = release_dir / "web"
        release = {
            "label": f'{self.config["label_prefix"]}.api-{candidate}',
            "revision": revision, "managed_revision": revision, "directory": str(release_dir),
            "python": python,
        }
        write_json(self.slot_file(candidate), release)
        write_json(self.pending_file, {"previous": previous, "candidate": candidate})
        try:
            # launchd starts the API independently of web staging. The active
            # gateway slot stays selected until both steps have succeeded.
            startup_started = time.monotonic()
            self.start(candidate, release)
            web_started = time.monotonic()
            stage_web(build, self.root / f"web-{previous}", web)
            link_atomic(self.root / f"web-{candidate}", web)
            print(f"Web files prepared in {time.monotonic() - web_started:.1f}s while the API warmed.", flush=True)
            wait_for(lambda: self.ready(self.local_api(candidate), revision=revision, workers="standby"),
                     600, "Candidate API readiness")
        except BaseException:
            self.rollback()
            raise
        print(f"Candidate {revision[:12]} ready on slot {candidate} in {time.monotonic() - startup_started:.1f}s; "
              "public traffic is unchanged.")

    def releases(self):
        directory = self.root / "releases"
        directory.mkdir(exist_ok=True)
        return directory

    def start(self, slot, release):
        directory = Path(release["directory"])
        launcher = self.root / "start-api.sh"
        write_atomic(launcher, SCRIPT.read_bytes(), 0o700)
        label = release["label"]
        plist = {
            "Label": label,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ExitTimeOut": 35,
            "WorkingDirectory": str(directory / "backend"),
            "ProgramArguments": [
                str(launcher), self.config["runtime_env"], release["revision"],
                str(directory / "workers.enabled"), str(self.root / "workers.lock"),
                self.config["uploads"], self.config["secure_uploads"], release["python"],
                str(self.ports[slot]),
            ],
            "StandardOutPath": str(directory / "api.log"),
            "StandardErrorPath": str(directory / "api.log"),
        }
        plist_file = Path(self.config["launch_agents"]) / f"{label}.plist"
        write_atomic(plist_file, plistlib.dumps(plist))
        run("/bin/launchctl", "enable", f"{DOMAIN}/{label}")
        run("/bin/launchctl", "bootstrap", DOMAIN, str(plist_file))

    def stop(self, slot):
        release = json.loads(self.slot_file(slot).read_text())
        label = release["label"]
        run("/bin/launchctl", "disable", f"{DOMAIN}/{label}")
        unloaded = subprocess.run(["/bin/launchctl", "bootout", f"{DOMAIN}/{label}"],
                                  capture_output=True, text=True, timeout=55)
        if unloaded.returncode and service_pid(label):
            raise RuntimeError("Could not stop the retired launchd service")
        wait_for(lambda: service_pid(label) is None and not port_open(self.ports[slot]), 45, "Retiring previous API")

    def promote(self):
        plan = json.loads(self.pending_file.read_text())
        slot = plan["candidate"]
        revision = json.loads(self.slot_file(slot).read_text())["revision"]
        if self.active != plan["previous"]:
            raise RuntimeError("Candidate already selected; run finish or rollback")
        if not self.ready(self.local_api(slot), revision=revision, workers="standby"):
            raise RuntimeError("Candidate is not ready in standby")
        try:
            self.select(slot)
            wait_for(lambda: self.verify_public(slot, revision), 30, "Candidate through public gateway")
        except BaseException:
            self.select(plan["previous"])
            raise
        print(f"Gateway is serving {revision[:12]}. Previous API continues draining.")

    def finish(self):
        plan = json.loads(self.pending_file.read_text())
        old, slot = plan["previous"], plan["candidate"]
        release = json.loads(self.slot_file(slot).read_text())
        revision = release["revision"]
        if self.active != slot or not self.verify_public(slot, revision):
            raise RuntimeError("Candidate is not healthy through the gateway")
        signal_file = Path(release["directory"]) / "workers.enabled"
        if not signal_file.exists():
            if port_open(self.ports[old]):
                self.drain(old)
            if not self.verify_public(slot, revision):
                raise RuntimeError("Candidate lost readiness while the previous API was draining")
            self.stop(old)
            write_atomic(signal_file, b"active\n")
        wait_for(lambda: self.ready(self.local_api(slot), revision=revision, workers="active"),
                 60, "Background worker handoff")
        self.pending_file.unlink()
        print(f"Release {revision[:12]} verified; previous API retired and scheduled work moved.")

    def drain(self, slot):
        # Existing HTTP requests and WebSockets continue to use the old
        # upstream until they close. Keep it running if there is active work.
        port = self.ports[slot]
        previous_release = json.loads(self.slot_file(slot).read_text())
        timeout = self.config.get("drain_timeout", 120)
        previous_headers, _ = request(self.local_api(slot), "/health/ready")
        if previous_release.get("managed_revision") and "X-Syroce-In-Flight-HTTP" in previous_headers:
            # Once the grace window ends, let Uvicorn close any remaining
            # realtime sockets normally. Plain HTTP traffic must still drain.
            try:
                wait_for(lambda: not self.established_connections(port),
                         min(10, timeout), "Previous realtime connections")
            except RuntimeError:
                print("Realtime clients may reconnect when the previous process exits.", flush=True)
            wait_for(lambda: self.http_drained(slot), timeout, "Previous HTTP requests draining")
        else:
            wait_for(lambda: not self.established_connections(port), timeout,
                     "Previous connections draining; retry finish after they clear")

    def http_drained(self, slot):
        for pause in (0, 0.5):
            time.sleep(pause)
            headers, _ = request(self.local_api(slot), "/health/ready")
            if headers.get("X-Syroce-In-Flight-HTTP") != "0":
                return False
        return True

    @staticmethod
    def established_connections(port):
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:ESTABLISHED", "-Fp"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode not in (0, 1) or result.stderr:
            raise RuntimeError(f"Could not inspect connections to port {port}")
        return any(line.startswith("p") for line in result.stdout.splitlines())

    def rollback(self):
        plan = json.loads(self.pending_file.read_text())
        old, slot = plan["previous"], plan["candidate"]
        if not self.ready(self.local_api(old)):
            raise RuntimeError("Previous API is no longer ready; keep the current API serving")
        revision = json.loads(self.slot_file(old).read_text()).get("managed_revision")
        self.select(old)
        wait_for(lambda: self.verify_public(old, revision), 20, "Rollback through gateway")
        wait_for(lambda: not self.established_connections(self.ports[slot]),
                 self.config.get("drain_timeout", 120), "Rejected connections draining")
        self.stop(slot)
        self.pending_file.unlink()
        print("Previous release is serving again.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "promote", "finish", "rollback"):
        commands.add_parser(name)
    commands.add_parser("public-content-routes")
    for name in ("prepare", "publish"):
        prepare = commands.add_parser(name)
        prepare.add_argument("--checkout", type=Path, required=True)
        prepare.add_argument("--build", type=Path, required=True)
        prepare.add_argument("--commit", required=True)
        prepare.add_argument("--python", type=Path)
        prepare.add_argument("--compatible-migrations", action="store_true")
    args = parser.parse_args()
    release = Release(args.settings)
    with deployment_lock(release.root):
        if args.command in {"prepare", "publish"}:
            if args.command == "publish":
                release.setup()
            release.prepare(args.checkout, args.build, args.commit, args.compatible_migrations, args.python)
            if args.command == "publish":
                release.promote()
                release.finish()
        else:
            getattr(release, args.command.replace("-", "_"))()


if __name__ == "__main__":
    main()

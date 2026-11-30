#!/usr/bin/env python3
"""Keep Droplet database settings aligned with the active DigitalOcean database."""

import argparse
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

ENTRY = re.compile(r"^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=(.*)$")
SENSITIVE_SETTINGS = ("MONGO_URL", "DB_NAME", "DIGITALOCEAN_BACKUP_API_TOKEN",
                      "DIGITALOCEAN_BACKUP_CLUSTER_ID", "DIGITALOCEAN_BACKUP_DATA_IMPORTED_AT")


def scalar(raw):
    raw = raw.strip()
    if raw.startswith(("'", '"')):
        match = re.fullmatch(r"""(['"])(.*?)\1(?:\s*(?:#.*)?)""", raw)
        if not match:
            raise ValueError("Invalid quoted database setting")
        return match[2]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def managed_settings(lines):
    values = {}
    for line in lines:
        match = ENTRY.match(line)
        if match and match[1] in SENSITIVE_SETTINGS:
            if match[1] in values:
                raise ValueError("Duplicate database or backup settings")
            values[match[1]] = match[2].strip()
    if any(not scalar(values.get(key, "")) for key in SENSITIVE_SETTINGS):
        raise ValueError("Missing production database or backup settings")
    parsed = urlsplit(scalar(values["MONGO_URL"]))
    host = parsed.hostname or ""
    if (
        scalar(values["DB_NAME"]) != "syroce-pms"
        or parsed.scheme != "mongodb+srv"
        or not (host.startswith("private-") and host.endswith(".mongo.ondigitalocean.com"))
        or not parsed.username
        or not parsed.password
        or parse_qs(parsed.query).get("tls", ["true"]) != ["true"]
    ):
        raise ValueError("The production MongoDB URI must use the private DigitalOcean endpoint")
    return values


def cleaned(lines, *, backend=False):
    for line in lines:
        match = ENTRY.match(line)
        key = match[1] if match else ""
        obsolete = key.startswith("ATLAS_") or key == "MONGO_ATLAS_URI"
        override = backend and (key == "MONGO_URL" or key.startswith("DIGITALOCEAN_BACKUP_"))
        if obsolete or override:
            scalar(match[2])
        else:
            yield line


def update(path, original, updated):
    if updated == original:
        path.chmod(0o600)
        return False
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.sync-", delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(updated.encode())
            handle.flush()
            os.fsync(handle.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    return True


def align(root, *, check=False):
    top, backend = root / ".env", root / "backend/.env"
    for path in (top, backend):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Production environment files must be regular files")
    live, local = (path.read_bytes().decode() for path in (top, backend))
    live_lines, local_lines = (value.splitlines(keepends=True) for value in (live, local))
    values = managed_settings(live_lines)
    top_content = "".join(cleaned(live_lines))
    local_base = "".join(cleaned(local_lines, backend=True))
    if local_base and not local_base.endswith("\n"):
        local_base += "\n"
    local_content = local_base + "MONGO_URL=" + values["MONGO_URL"] + "\n"
    if check:
        if (
            (live, local) != (top_content, local_content)
            or any(path.stat().st_mode & 0o777 != 0o600 for path in (top, backend))
        ):
            raise ValueError("Production environment needs database secret alignment")
        print("Production database settings are aligned")
        return
    changes = sum((
        update(top, live, top_content),
        update(backend, local, local_content),
    ))
    print(f"Production database settings aligned ({changes} environment files updated)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", type=Path, default=Path("/opt/syroce-pms"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        align(args.project_dir, check=args.check)
    except ValueError as exc:
        # urlsplit can include credential text in some exception messages.
        message = str(exc) if exc.args and str(exc).startswith((
            "Invalid quoted database setting", "Duplicate database", "Missing production",
            "The production MongoDB URI", "Production environment",
        )) else "Invalid production database configuration"
        raise SystemExit(message) from None

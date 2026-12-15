#!/usr/bin/env python3
"""Bundle committed on-premises source and add a SHA-256 checksum."""

import argparse
from hashlib import file_digest
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    with tempfile.TemporaryFile() as raw:
        subprocess.run(
            ["git", "archive", "--format=tar", sha, "backend", "frontend", "worker",
             "deploy/on-prem"],
            cwd=REPO, stdout=raw, check=True,
        )
        raw.seek(0)
        with tarfile.open(fileobj=raw) as source, tarfile.open(output, "x:gz") as bundle:
            for entry in source:
                bundle.addfile(entry, source.extractfile(entry) if entry.isfile() else None)
            revision = (sha + "\n").encode()
            entry = tarfile.TarInfo("deploy/on-prem/REVISION")
            entry.size = len(revision)
            entry.mode = 0o644
            bundle.addfile(entry, io.BytesIO(revision))
    with output.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    output.with_name(output.name + ".sha256").write_text(f"{digest}  {output.name}\n")
    print(output)


if __name__ == "__main__":
    main()

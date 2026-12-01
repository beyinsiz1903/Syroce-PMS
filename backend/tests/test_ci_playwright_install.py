"""Exercise the browser gate without Docker, network, or package installation."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PLAYWRIGHT_CLI = "node_modules/@playwright/test/cli.js"
LAYOUT_CONFIG = "--config=playwright.rate-layout.config.js"


@pytest.mark.parametrize("docker_exit,smoke_exit,layout_exit", [(0, 0, 0), (42, 0, 0), (0, 43, 0), (0, 0, 44)])
def test_browser_gate_runs_both_suites_in_matching_image(tmp_path, docker_exit, smoke_exit, layout_exit):
    workflow = yaml.safe_load((ROOT / ".github/workflows/frontend-quality.yml").read_text())
    job = workflow["jobs"]["e2e-smoke"]
    step = next(step for step in job["steps"] if step.get("name") == "Run e2e smoke and rate manager responsive layout")
    assert not job.get("continue-on-error")
    assert not step.get("continue-on-error")
    assert "if" not in step

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    workspace = tmp_path / "test workspace"
    workspace.mkdir()
    (bin_dir / "node").write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['-p', \"require('./frontend/node_modules/@playwright/test/package.json').version\"]:\n"
        "    print('1.59.9')\n"
        "    sys.exit(0)\n"
        "assert args[:2] == ['node_modules/@playwright/test/cli.js', 'test']\n"
        "with pathlib.Path(os.environ['PW_TEST_EVIDENCE']).open('a') as evidence:\n"
        "    evidence.write(json.dumps(args) + '\\n')\n"
        "sys.exit(int(os.environ['PW_LAYOUT_EXIT' if len(args) > 2 else 'PW_SMOKE_EXIT']))\n"
    )
    (bin_dir / "docker").write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "pathlib.Path(os.environ['PW_DOCKER_EVIDENCE']).write_text(json.dumps(args))\n"
        "assert args[-3:-1] == ['bash', '-ec']\n"
        "result = int(os.environ['PW_DOCKER_EXIT'])\n"
        "sys.exit(result or subprocess.run(args[-3:]).returncode)\n"
    )
    for executable in bin_dir.iterdir():
        executable.chmod(0o755)

    docker_evidence = tmp_path / "docker.json"
    test_evidence = tmp_path / "playwright.jsonl"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=workspace,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GITHUB_WORKSPACE": str(workspace),
            "PW_DOCKER_EVIDENCE": str(docker_evidence),
            "PW_TEST_EVIDENCE": str(test_evidence),
            "PW_DOCKER_EXIT": str(docker_exit),
            "PW_SMOKE_EXIT": str(smoke_exit),
            "PW_LAYOUT_EXIT": str(layout_exit),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == (docker_exit or smoke_exit or layout_exit), result.stderr

    command = json.loads(docker_evidence.read_text())
    assert command[0] == "run"
    assert command[-4] == "mcr.microsoft.com/playwright:v1.59.9-noble"
    assert command[command.index("--workdir") + 1] == str(workspace / "frontend")
    assert command[command.index("--volume") + 1] == f"{workspace}/frontend:{workspace}/frontend"

    suites = []
    if not docker_exit:
        suites.append([PLAYWRIGHT_CLI, "test"])
        if not smoke_exit:
            suites.append([PLAYWRIGHT_CLI, "test", LAYOUT_CONFIG])
    observed = [json.loads(line) for line in test_evidence.read_text().splitlines()] if test_evidence.exists() else []
    assert observed == suites

"""Regression guards for Compose deployment configuration."""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_github_workflows_do_not_target_retired_digitalocean_services():
    workflows = REPO_ROOT / ".github/workflows"
    retired_targets = (
        "digitalocean/action-doctl",
        "doctl apps",
        "secrets.digitalocean_access_token",
        "secrets.droplet_ip",
        "secrets.droplet_ssh_key",
    )
    violations = []
    for workflow in sorted(workflows.iterdir()):
        if workflow.suffix not in {".yml", ".yaml"}:
            continue
        definition = workflow.read_text(encoding="utf-8").lower()
        violations.extend((workflow.name, target) for target in retired_targets if target in definition)
    assert not violations, f"DigitalOcean deployment references in active workflows: {violations}"
    assert not (REPO_ROOT / ".do/app.yaml").exists()


def test_frontend_waits_for_backend_health_before_static_nginx_dns_resolution():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text())
    assert compose["services"]["frontend"]["depends_on"]["backend"]["condition"] == "service_healthy"
    assert "healthcheck" in compose["services"]["backend"]
    assert "healthcheck" in compose["services"]["frontend"]


def test_registry_overlay_uses_ci_names_and_does_not_change_service_safety_settings():
    overlay = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.registry.yml").read_text())
    services = overlay["services"]
    assert set(services) == {"backend", "frontend", "worker", "beat"}
    for name, service in services.items():
        assert set(service) == {"image"}
        image_service = "worker" if name == "beat" else name
        assert service["image"] == (
            "${DEPLOY_IMAGE_PREFIX:?CI registry prefix required}-"
            f"{image_service}:${{DEPLOY_SHA:?Exact CI revision required}}"
        )
    pipeline = (REPO_ROOT / ".github/workflows/ci-cd.yml").read_text()
    assert "IMAGE_PREFIX: ${{ github.repository_owner }}/syroce" in pipeline
    for service in ("backend", "frontend", "worker"):
        assert f"${{{{ env.IMAGE_PREFIX }}}}-{service}:${{{{ github.sha }}}}" in pipeline


def test_healthwatch_uses_compose_services_and_single_replica_defaults():
    script = (REPO_ROOT / "deploy" / "syroce-healthwatch.sh").read_text(
        encoding="utf-8"
    )

    assert "compose ps --status running -q" in script
    assert "HEALTHWATCH_BACKEND_REPLICAS:-1" in script
    assert "HEALTHWATCH_FRONTEND_REPLICAS:-1" in script
    assert "HEALTHWATCH_WORKER_REPLICAS:-1" in script
    assert "backend-2" not in script
    assert "worker-2" not in script


def test_compose_and_frontend_pin_patched_nginx():
    for name in ("frontend/Dockerfile", "docker-compose.prod.yml",
                 "deploy/docker-compose.production.yml", "infra/docker-compose.full-stack.yml"):
        content = (REPO_ROOT / name).read_text()
        assert "nginx:1.25-alpine" not in content
        assert "nginx:1.30.7-alpine@sha256:" in content

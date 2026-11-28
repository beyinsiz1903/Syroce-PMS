#!/usr/bin/env python3
"""Cached SHA-image rollback. Dry-run by default; never builds, pulls or edits DBs.

Apply requires a separately reviewed schema-compatibility acknowledgement.
Rehearse on an isolated stack first; a healthy container is not proof of
financial recovery or arbitrary schema compatibility.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

SPEC = importlib.util.spec_from_file_location('rollback_retention', Path(__file__).with_name('image-retention.py'))
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)
ROOT = Path(__file__).resolve().parents[1]


def plan(snapshot, prefix, history, current, target):
    policy.require(bool(policy.PREFIX.fullmatch(prefix)), 'Invalid image prefix')
    policy.require(bool(policy.SHA.fullmatch(current)) and bool(policy.SHA.fullmatch(target)), 'Exact SHA revisions required')
    policy.require(current != target, 'Target is already current')
    policy.require(isinstance(history, list) and 1 <= len(history) <= policy.KEEP
                   and all(isinstance(s, str) and policy.SHA.fullmatch(s) for s in history)
                   and len(set(history)) == len(history), 'Invalid verified release history')
    # A failed candidate may never have reached verified history. Only the
    # rollback TARGET must be certified; current identity is checked below.
    policy.require(target in history, 'Target must be in verified release history')
    refs = {}
    for image in snapshot['images']:
        for tag in image['tags'] or []:
            policy.require(tag not in refs, 'Ambiguous local image tag')
            refs[tag] = image['id']
    managed = [c for c in snapshot['containers'] if c['project'] == 'syroce-pms']
    policy.require(len(managed) == 5 and {c['service'] for c in managed} == policy.RUNTIME,
                   'Unexpected managed container topology')
    # An unhealthy current service is a reason to recover, not a reason to
    # refuse rollback. Its revision and image identity must still be known.
    target_refs = {s: f'{prefix}-{s}:{target}' for s in policy.SERVICES}
    policy.require(all(ref in refs for ref in target_refs.values()), 'Target image set is not fully cached')
    for c in managed:
        if c['service'] == 'nginx':
            policy.require(c['running'] and c['health'] == 'healthy', 'Proxy must remain healthy during application rollback')
            continue
        service = 'worker' if c['service'] == 'beat' else c['service']
        expected = f'{prefix}-{service}:{current}'
        policy.require(c['reference'] == expected and refs.get(expected) == c['image'],
                       'Current revision is mixed, missing or retagged')
    return {'current': current, 'target': target, 'prefix': prefix, 'current_was_verified': current in history,
            'target_images': {s: {'reference': ref, 'id': refs[ref]} for s, ref in sorted(target_refs.items())},
            'proxy': next(c for c in managed if c['service'] == 'nginx'),
            'volumes': sorted(snapshot['volumes'])}


def run(args, env):
    result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    # Config and command output may contain environment values. Never print it.
    policy.require(result.returncode == 0, 'Rollback command failed: ' + ' '.join(args[:3]))
    return result.stdout


def compose(env, files=None):
    if files is not None:
        return ['docker', 'compose', '-p', 'syroce-pms'] + [part for file in files for part in ('-f', str(file))]
    return ['docker', 'compose', '-p', 'syroce-pms', '-f', 'docker-compose.prod.yml',
            '-f', 'deploy/docker-compose.registry.yml']


def validate_config(config, proposed):
    services = config.get('services', {})
    policy.require(set(services) == policy.RUNTIME, 'Unexpected Compose service set')
    for service in policy.RUNTIME - {'nginx'}:
        source = 'worker' if service == 'beat' else service
        policy.require(services[service].get('image') == proposed['target_images'][source]['reference'],
                       'Compose does not resolve the exact target images')
    policy.require(services['nginx'].get('image') == proposed['proxy']['reference'], 'Rollback must not change the proxy image')


def verify_after(before, after, proposed, *, require_healthy=True):
    policy.require(sorted(after['volumes']) == proposed['volumes'], 'Volume inventory changed during rollback')
    managed = [c for c in after['containers'] if c['project'] == 'syroce-pms']
    policy.require(len(managed) == 5 and {c['service'] for c in managed} == policy.RUNTIME,
                   'Post-rollback topology mismatch')
    for c in managed:
        if require_healthy:
            policy.require(c['running'] and c['health'] == 'healthy', 'Post-rollback service is not healthy')
        if c['service'] == 'nginx':
            policy.require(all(c[key] == proposed['proxy'][key] for key in ('id', 'image', 'reference', 'project', 'service')),
                           'Proxy container was replaced or changed')
        else:
            source = 'worker' if c['service'] == 'beat' else c['service']
            target = proposed['target_images'][source]
            policy.require(c['reference'] == target['reference'] and c['image'] == target['id'],
                           'Post-rollback image does not match the planned cached image')
    foreign_before = [c for c in before['containers'] if c['project'] != 'syroce-pms']
    foreign_after = [c for c in after['containers'] if c['project'] != 'syroce-pms']
    policy.require(foreign_before == foreign_after, 'Unrelated container inventory changed')


def validate_health(health, target):
    policy.require(health.get('status') == 'healthy' and health.get('commit') == target,
                   'Public health/revision does not match the rollback target')


def public_health(url, target):
    with urlopen(url, timeout=15) as response:
        policy.require(response.status == 200, 'Public health check failed')
        health = json.load(response)
    validate_health(health, target)


def execute(proposed, before, env, *, health_url, compose_files=None, proxy_health_only=False):
    command = compose(env, compose_files)
    run(command + ['up', '-d', '--no-build', '--pull', 'never', '--no-deps', '--wait',
                   '--wait-timeout', '180', 'backend', 'frontend', 'worker', 'beat'], env)
    run(command + ['exec', '-T', 'nginx', 'nginx', '-t'], env)
    run(command + ['exec', '-T', 'nginx', 'nginx', '-s', 'reload'], env)
    # Proxy health status may lag its successful reload by one check cycle.
    # Retry only health convergence; wrong images, volumes or identities fail
    # immediately and can never be hidden by a later healthy response.
    for attempt in range(19):
        after = policy.inventory()
        verify_after(before, after, proposed, require_healthy=False)
        managed = [c for c in after['containers'] if c['project'] == 'syroce-pms']
        if all(c['running'] and c['health'] == 'healthy' for c in managed):
            verify_after(before, after, proposed)
            if proxy_health_only:
                payload = run(command + ['exec', '-T', 'nginx', 'curl', '--fail', '--silent',
                                          'http://127.0.0.1/api/health'], env)
                validate_health(json.loads(payload), proposed['target'])
            else:
                public_health(health_url, proposed['target'])
            return
        if attempt < 18:
            time.sleep(5)
    raise policy.PolicyError('Rollback health did not converge within ninety seconds')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image-prefix', required=True)
    parser.add_argument('--current-sha', required=True)
    parser.add_argument('--target-sha', required=True)
    parser.add_argument('--state', type=Path, default=policy.STATE)
    parser.add_argument('--report-dir', type=Path, required=True)
    parser.add_argument('--health-url', default='https://pms.syroce.com/api/health')
    parser.add_argument('--schema-compatible', action='store_true', help='Operator reviewed this exact release pair and database compatibility')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--proxy-health-only', action='store_true', help='Isolated rehearsal: validates proxy-container route, NOT public route')
    parser.add_argument('--compose-base', type=Path, default=ROOT / 'docker-compose.prod.yml')
    parser.add_argument('--compose-overlay', type=Path, default=ROOT / 'deploy/docker-compose.registry.yml')
    args = parser.parse_args(argv)
    started = time.monotonic()
    report = {'at_utc': datetime.now(UTC).isoformat(), 'apply': args.apply,
              'schema_compatibility_acknowledged': args.schema_compatible, 'status': 'preflight',
              'health_scope': 'proxy-container' if args.proxy_health_only else 'public'}
    # Exclusive creation preserves every prior receipt. Never overwrite proof.
    args.report_dir.mkdir(parents=True, exist_ok=True)
    receipt = args.report_dir / f'rollback-{uuid.uuid4().hex}.json'
    with receipt.open('x') as stream:
        os.chmod(receipt, 0o600)
        json.dump(report, stream)
    try:
        with policy.deployment_lock():
            history = policy.load_history(args.state, args.image_prefix)
            before = policy.inventory()
            proposed = plan(before, args.image_prefix, history, args.current_sha, args.target_sha)
            report['plan'] = proposed
            env = {**os.environ, 'DEPLOY_SHA': args.target_sha, 'DEPLOY_IMAGE_PREFIX': args.image_prefix}
            files = [args.compose_base.resolve(), args.compose_overlay.resolve()]
            policy.require(all(file.is_file() for file in files), 'Compose file missing')
            config_text = run(compose(env, files) + ['config', '--format', 'json'], env)
            validate_config(json.loads(config_text), proposed)
            report['compose_config_sha256'] = hashlib.sha256(config_text.encode()).hexdigest()
            if args.apply:
                policy.require(args.schema_compatible, 'Explicit review of schema compatibility is required before apply')
                # Persist intent BEFORE service replacement, including pinned IDs.
                report['status'] = 'applying'
                receipt.write_text(json.dumps(report, indent=2))
                execute(proposed, before, env, health_url=args.health_url, compose_files=files, proxy_health_only=args.proxy_health_only)
                report['status'] = 'success'
            else:
                report['status'] = 'dry_run'
    except Exception as error:
        mutations_started = report['status'] == 'applying'
        report['status'] = 'failed'
        report['error_type'] = type(error).__name__
        report['manual_recovery_required'] = mutations_started
        if isinstance(error, policy.PolicyError):
            report['reason'] = str(error)
        # Never include raw command/config/error text that can expose credentials.
        return_code = 1
    else:
        return_code = 0
    finally:
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        receipt.write_text(json.dumps(report, indent=2))
        print(json.dumps({'status': report['status'], 'report': str(receipt)}))
    return return_code


if __name__ == '__main__':
    raise SystemExit(main())

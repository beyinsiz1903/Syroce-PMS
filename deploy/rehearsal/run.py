#!/usr/bin/env python3
"""Destructive recovery rehearsal ONLY on a disposable GitHub-hosted runner.

No production credentials are accepted. The application containers have no
outbound network. All DB deletion and cache eviction are confined to labelled
fixture containers on that same internal network.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / 'rehearsal-results'
BASE = ROOT / 'deploy/rehearsal/compose.yml'
OVERLAY = ROOT / 'deploy/docker-compose.registry.yml'
HEALTH = 'http://127.0.0.1:18780/api/health'
LABEL = 'syroce.rehearsal=true'


def command(args, *, stdin=None, check=True, timeout=600):
    result = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
    if check and result.returncode:
        # These containers contain only declared synthetic fixture values.
        # Never dump host environment, Docker auth or registry credentials.
        raise RuntimeError('Command failed: ' + ' '.join(args[:4]) + '\n' + result.stdout[-3000:] + result.stderr[-3000:])
    return result.stdout


def compose(*args):
    return command(['docker', 'compose', '-p', 'syroce-pms', '-f', str(BASE), '-f', str(OVERLAY), *args])


def request(path, *, body=None, token=None):
    # Internal networks intentionally have no externally reachable gateway.
    # Exercise the proxy from its own network namespace rather than weakening
    # isolation to expose a host port. No production URL is requested.
    args = ['exec', '-T', 'nginx', 'curl', '--fail', '--silent', '--show-error', '--max-time', '30',
            '-H', 'Content-Type: application/json']
    if token:
        args += ['-H', 'Authorization: Bearer ' + token]
    if body:
        args += ['--data-binary', json.dumps(body)]
    args += ['http://127.0.0.1' + path]
    return json.loads(compose(*args))


def health(revision):
    last = {}
    for _ in range(45):
        try:
            row = request('/api/health')
            last = {'status': row.get('status'), 'commit': row.get('commit')}
            if row.get('status') == 'healthy' and row.get('commit') == revision:
                return
        except Exception as error:
            last = {'error_type': type(error).__name__}
        time.sleep(2)
    raise RuntimeError('Exact rehearsal revision failed health readiness: ' + json.dumps(last))


def fixture(mode):
    backend = compose('ps', '-q', 'backend').strip()
    assert backend
    source = (ROOT / 'deploy/rehearsal/fixture.py').read_text()
    result = command(['docker', 'exec', '-i', backend, 'python', '-', mode], stdin=source)
    lines = [json.loads(line) for line in result.splitlines() if line.startswith('{')]
    assert lines
    return lines[-1]


def isolation():
    network = os.environ['REHEARSAL_NETWORK']
    assert command(['docker', 'network', 'inspect', '--format', '{{.Internal}}', network]).strip() == 'true'
    for container in ['rehearsal-mongo', 'rehearsal-redis']:
        assert command(['docker', 'inspect', '--format', '{{index .Config.Labels "syroce.rehearsal"}}', container]).strip() == 'true'
    containers = compose('ps', '-q').splitlines() + ['rehearsal-mongo', 'rehearsal-redis']
    for container in containers:
        networks = json.loads(command(['docker', 'inspect', '--format', '{{json .NetworkSettings.Networks}}', container]))
        assert set(networks) == {network}, 'Unexpected external network attachment'


def rollout(revision, first=False):
    os.environ['DEPLOY_SHA'] = revision
    names = [] if first else ['backend', 'frontend', 'worker', 'beat']
    compose('up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '240', *names)
    compose('exec', '-T', 'nginx', 'nginx', '-t')
    compose('exec', '-T', 'nginx', 'nginx', '-s', 'reload')
    health(revision)
    isolation()


def financial_http_read():
    login = request('/api/auth/login', body={'email': 'recovery.operator@example.com',
                                           'password': 'SyntheticRecoveryFixture-Only-29'})
    token = login['access_token']
    row = request('/api/folio/fixture-recovery-folio', token=token)
    assert row['balance'] == 120
    assert row['folio']['tenant_id'] == 'fixture-recovery-tenant'
    assert sum(c['total'] for c in row['charges']) == 120
    assert len(row['charges']) == 1 and len(row['payments']) == 0


def main():
    assert os.environ.get('GITHUB_ACTIONS') == 'true'
    assert os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'Refuse non-disposable runners'
    assert re.fullmatch(r'syroce-recovery-\d+', os.environ['REHEARSAL_NETWORK'])
    RESULTS.mkdir(exist_ok=True)
    os.environ['DEPLOY_SHA'] = os.environ['REHEARSAL_CURRENT']
    if '--cleanup' in sys.argv:
        # Never remove arbitrary resources: require the exact rehearsal label.
        (RESULTS / 'application.log').write_text(compose('logs', '--no-color', '--tail=100'))
        if command(['docker', 'network', 'inspect', '--format', '{{index .Labels "syroce.rehearsal"}}',
                    os.environ['REHEARSAL_NETWORK']], check=False).strip() == 'true':
            compose('down')  # Only this ephemeral app project; no -v/image pruning.
            for name in ['rehearsal-mongo', 'rehearsal-redis']:
                if command(['docker', 'inspect', '--format', '{{index .Config.Labels "syroce.rehearsal"}}', name], check=False).strip() == 'true':
                    command(['docker', 'rm', '-f', name])
            command(['docker', 'network', 'rm', os.environ['REHEARSAL_NETWORK']])
        return
    assert not command(['docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project=syroce-pms']).strip()
    current, target = os.environ['REHEARSAL_CURRENT'], os.environ['REHEARSAL_TARGET']
    assert current == 'a9beed29c4d456e4b7e678ba39e4dfbcfeb23fcb' and target == '1409fad4aa7d085c32aaab10d52552dca21b03d7'
    # The selected deployed pair changes only CI readiness; schema/app code is
    # identical. Do not turn this rehearsal into blanket schema approval.
    for revision in [current, target]:
        for service in ['backend', 'frontend', 'worker']:
            command(['docker', 'pull', f"{os.environ['DEPLOY_IMAGE_PREFIX']}-{service}:{revision}"])
    for image in ['mongo:7', 'redis:7', 'nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3']:
        command(['docker', 'pull', image])
    command(['docker', 'network', 'create', '--internal', '--label', LABEL, os.environ['REHEARSAL_NETWORK']])
    command(['docker', 'run', '-d', '--name', 'rehearsal-mongo', '--label', LABEL, '--network', os.environ['REHEARSAL_NETWORK'],
             'mongo:7', 'mongod', '--replSet', 'rs0', '--bind_ip_all'])
    command(['docker', 'run', '-d', '--name', 'rehearsal-redis', '--label', LABEL, '--network', os.environ['REHEARSAL_NETWORK'], 'redis:7'])
    for _ in range(30):
        response = command(['docker', 'exec', 'rehearsal-mongo', 'mongosh', '--quiet', '--eval',
            'try { print(rs.status().myState) } catch(e) { rs.initiate({_id:"rs0",members:[{_id:0,host:"rehearsal-mongo:27017"}]}); }'], check=False)
        if response.strip() == '1':
            break
        time.sleep(2)
    else:
        raise RuntimeError('Fixture Mongo primary not ready')
    rollout(target, first=True)
    rollout(current)
    fixture('seed')
    financial_http_read()
    before = fixture('snapshot')
    # Quiesce all application writers before the consistent fixture backup.
    compose('stop', 'backend', 'frontend', 'worker', 'beat')
    isolation()
    command(['docker', 'exec', 'rehearsal-mongo', 'mongodump', '--db', 'rollback_rehearsal', '--gzip', '--archive=/tmp/recovery.archive.gz'])
    backup_at = time.time()
    command(['docker', 'exec', 'rehearsal-mongo', 'mongosh', 'rollback_rehearsal', '--quiet', '--eval',
             'assert(db.getName()==="rollback_rehearsal"); db.folio_charges.insertOne({id:"fixture-after-backup",tenant_id:"fixture-recovery-tenant",total:1});'])
    # Intentional loss of ONE post-backup synthetic event proves the restore
    # boundary is the backup point, not an invented zero-RPO claim.
    disaster_at = time.time()
    isolation()
    command(['docker', 'exec', 'rehearsal-mongo', 'mongosh', 'rollback_rehearsal', '--quiet', '--eval',
             'assert(db.getName()==="rollback_rehearsal"); db.dropDatabase();'])
    command(['docker', 'exec', 'rehearsal-mongo', 'mongorestore', '--drop', '--gzip', '--archive=/tmp/recovery.archive.gz'])
    command(['docker', 'exec', 'rehearsal-redis', 'redis-cli', 'FLUSHDB'])
    rollout(current)
    assert fixture('snapshot') == before, 'Restored business records differ from backup boundary'
    fixture('verify')
    financial_http_read()
    recovery_seconds = time.time() - disaster_at
    state = RESULTS / 'verified-history.json'
    state.write_text(json.dumps({'version': 1, 'image_prefix': os.environ['DEPLOY_IMAGE_PREFIX'], 'successful_releases': [target, current]}))
    command(['sudo', 'install', '-m', '0666', '/dev/null', '/var/lock/syroce-pms-deploy.lock'])
    rollback_start = time.time()
    command([sys.executable, 'deploy/rollback-registry.py', '--image-prefix', os.environ['DEPLOY_IMAGE_PREFIX'],
        '--current-sha', current, '--target-sha', target, '--state', str(state), '--report-dir', str(RESULTS / 'rollback'),
        '--compose-base', str(BASE), '--compose-overlay', str(OVERLAY), '--health-url', HEALTH,
        '--schema-compatible', '--proxy-health-only', '--apply'])
    health(target)
    isolation()
    financial_http_read()
    assert fixture('snapshot') == before, 'Rollback changed financial business records'
    result = {'status': 'passed', 'source': current, 'rollback_target': target, 'network': 'internal-only', 'health_scope': 'proxy-container; not public TLS',
        'synthetic_fixture_only': True, 'schema_pair': 'application/schema-identical deployed pair',
        'fixture_recovery_seconds': round(recovery_seconds, 3), 'rollback_seconds': round(time.time() - rollback_start, 3),
        'backup_to_disaster_seconds': round(disaster_at - backup_at, 3), 'post_backup_synthetic_events_not_recovered': 1,
        'financial_snapshot': before, 'HTTP_folio_balance': 120,
        'production_backup_RPO_RTO_verified': False, 'production_rollback_performed': False}
    (RESULTS / 'recovery-acceptance.json').write_text(json.dumps(result, indent=2))
    print(json.dumps({'stage': 'recovery_and_rollback_passed; starting_bounded_soak'}), flush=True)
    backend = compose('ps', '-q', 'backend').strip()
    soak_seconds = 1800
    output = command(['docker', 'exec', '-i', '-e', f'REHEARSAL_SOAK_SECONDS={soak_seconds}', backend, 'python', '-'],
                     stdin=(ROOT / 'deploy/rehearsal/soak.py').read_text(), timeout=soak_seconds + 180)
    soak = next(json.loads(line) for line in reversed(output.splitlines()) if line.startswith('{'))
    assert soak['status'] == 'passed'
    assert fixture('snapshot') == before, 'Read soak changed financial business records'
    (RESULTS / 'soak-acceptance.json').write_text(json.dumps(soak, indent=2))
    result['bounded_soak'] = soak
    (RESULTS / 'acceptance.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == '__main__':
    main()

"""Rollback planner and fail-closed execution; never contact a live Docker host."""
import importlib.util
import json
import os
import subprocess
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest

from tests.test_image_retention import PREFIX, fixture, ref, sha

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('registry_rollback', ROOT / 'deploy/rollback-registry.py')
rollback = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rollback)


def planned(snapshot=None, history=None):
    return rollback.plan(snapshot or fixture(), PREFIX, history or [sha(4), sha(5), sha(6)], sha(6), sha(5))


def configuration(proposed):
    return {'services': {service: {'image': proposed['proxy']['reference'] if service == 'nginx'
            else proposed['target_images']['worker' if service == 'beat' else service]['reference']}
            for service in rollback.policy.RUNTIME}}


def after_snapshot(before, proposed):
    after = deepcopy(before)
    for container in after['containers']:
        if container['project'] == 'syroce-pms' and container['service'] != 'nginx':
            image = proposed['target_images']['worker' if container['service'] == 'beat' else container['service']]
            container.update(reference=image['reference'], image=image['id'], running=True, health='healthy')
    return after


def test_cached_target_is_pinned_and_unhealthy_current_can_recover():
    snapshot = fixture()
    next(c for c in snapshot['containers'] if c['service'] == 'backend')['health'] = 'unhealthy'
    result = planned(snapshot)
    assert result['target'] == sha(5)
    assert set(result['target_images']) == {'backend', 'frontend', 'worker'}
    rollback.verify_after(snapshot, after_snapshot(snapshot, result), result)


@pytest.mark.parametrize('case', ['unverified', 'partial', 'mixed', 'retagged', 'duplicate', 'proxy-down', 'extra'])
def test_ambiguous_or_unverified_release_refuses_planning(case):
    data = fixture()
    history = [sha(4), sha(5), sha(6)]
    if case == 'unverified':
        history.remove(sha(5))
    elif case == 'partial':
        data['images'] = [i for i in data['images'] if ref(5, 'worker') not in i['tags']]
    elif case == 'mixed':
        next(c for c in data['containers'] if c['service'] == 'backend')['reference'] = ref(4, 'backend')
    elif case == 'retagged':
        next(i for i in data['images'] if ref(6, 'backend') in i['tags'])['id'] = 'changed'
    elif case == 'duplicate':
        data['images'].append(deepcopy(data['images'][0]))
    elif case == 'proxy-down':
        next(c for c in data['containers'] if c['service'] == 'nginx')['running'] = False
    else:
        data['containers'].append(deepcopy(data['containers'][0]))
    with pytest.raises(rollback.policy.PolicyError):
        planned(data, history)


@pytest.mark.parametrize('case', ['wrong-image', 'volume-change', 'proxy-replaced', 'foreign-change', 'unhealthy'])
def test_postcheck_never_accepts_partial_or_unrelated_changes(case):
    before = fixture()
    before['containers'].append({'project': 'other', 'id': 'foreign'})
    proposed = planned(before)
    after = after_snapshot(before, proposed)
    if case == 'wrong-image':
        next(c for c in after['containers'] if c.get('service') == 'backend')['image'] = 'wrong'
    elif case == 'volume-change':
        after['volumes'].append('new-volume')
    elif case == 'proxy-replaced':
        next(c for c in after['containers'] if c.get('service') == 'nginx')['id'] = 'new-proxy'
    elif case == 'foreign-change':
        after['containers'][-1]['id'] = 'foreign-changed'
    else:
        next(c for c in after['containers'] if c.get('service') == 'worker')['health'] = 'unhealthy'
    with pytest.raises(rollback.policy.PolicyError):
        rollback.verify_after(before, after, proposed)


@pytest.mark.parametrize('apply,schema,expect', [(False, False, 'dry_run'), (True, False, 'failed'), (True, True, 'success')])
def test_command_preserves_history_and_only_changes_explicit_application_services(tmp_path, monkeypatch, apply, schema, expect):
    before = fixture()
    proposed = planned(before)
    after = after_snapshot(before, proposed)
    calls, health = [], []
    monkeypatch.setattr(rollback.policy, 'deployment_lock', nullcontext)
    snapshots = iter([before, after])
    monkeypatch.setattr(rollback.policy, 'inventory', lambda: next(snapshots))
    def run(args, env):
        calls.append(args)
        assert env['DEPLOY_SHA'] == sha(5)
        if 'config' in args:
            return json.dumps(configuration(proposed))
        return ''
    monkeypatch.setattr(rollback, 'run', run)
    monkeypatch.setattr(rollback, 'public_health', lambda url, target: health.append((url, target)))
    state = tmp_path / 'history.json'
    rollback.policy.save_history(state, PREFIX, [sha(4), sha(5), sha(6)])
    history = state.read_bytes()
    report_dir = tmp_path / 'reports'
    args = ['--current-sha', sha(6), '--target-sha', sha(5), '--image-prefix', PREFIX,
            '--state', str(state), '--report-dir', str(report_dir), '--health-url', 'http://127.0.0.1:18780/health']
    if apply:
        args.append('--apply')
    if schema:
        args.append('--schema-compatible')
    code = rollback.main(args)
    report = json.loads(next(report_dir.glob('*.json')).read_text())
    assert report['status'] == expect
    assert code == (1 if expect == 'failed' else 0)
    assert state.read_bytes() == history
    assert not any(word in c for c in calls for word in ('build', 'pull', 'down', 'rm', '--remove-orphans'))
    if expect == 'success':
        up = next(c for c in calls if 'up' in c)
        assert '--no-build' in up and up[up.index('--pull') + 1] == 'never'
        assert '--no-deps' in up and up[-4:] == ['backend', 'frontend', 'worker', 'beat']
        assert health == [('http://127.0.0.1:18780/health', sha(5))]
    else:
        assert not any('up' in c for c in calls)
        assert health == []
        assert report.get('manual_recovery_required', False) is False


def test_legacy_registry_host_refuses_before_git_or_docker(tmp_path):
    state = tmp_path / 'release-state.json'
    state.write_text('{}')
    result = subprocess.run(['bash', str(ROOT / 'deploy/rollback.sh'), '--dry-run', sha(5)],
                            env={**os.environ, 'SYROCE_RELEASE_STATE': str(state)}, capture_output=True, text=True)
    assert result.returncode == 2
    assert 'legacy rebuild rollback refused' in result.stdout


@pytest.mark.parametrize('status,commit', [('healthy', sha(5)), ('healthy', sha(6)), ('unhealthy', sha(5))])
def test_public_health_must_confirm_target_revision_not_merely_http200(monkeypatch, status, commit):
    import io
    class Response(io.StringIO):
        status = 200
    monkeypatch.setattr(rollback, 'urlopen', lambda *args, **kwargs: Response(json.dumps({'status': status, 'commit': commit})))
    if status == 'healthy' and commit == sha(5):
        rollback.public_health('http://127.0.0.1/health', sha(5))
    else:
        with pytest.raises(rollback.policy.PolicyError, match='revision'):
            rollback.public_health('http://127.0.0.1/health', sha(5))


def test_isolated_proxy_check_is_not_reported_as_public_delivery(monkeypatch):
    before = fixture()
    proposed = planned(before)
    after = after_snapshot(before, proposed)
    commands = []
    monkeypatch.setattr(rollback.policy, 'inventory', lambda: after)
    def run(args, env):
        commands.append(args)
        return json.dumps({'status': 'healthy', 'commit': sha(5)}) if 'curl' in args else ''
    monkeypatch.setattr(rollback, 'run', run)
    monkeypatch.setattr(rollback, 'public_health', lambda *a: pytest.fail('Unexpected public HTTP request'))
    rollback.execute(proposed, before, {}, health_url='unused', proxy_health_only=True)
    assert any('curl' in cmd for cmd in commands)


def test_health_probe_lag_waits_without_accepting_the_wrong_image(monkeypatch):
    before = fixture()
    proposed = planned(before)
    after = after_snapshot(before, proposed)
    pending = deepcopy(after)
    next(c for c in pending['containers'] if c['service'] == 'worker')['health'] = 'starting'
    snapshots = iter([pending, after])
    waits, checks = [], []
    monkeypatch.setattr(rollback.policy, 'inventory', lambda: next(snapshots))
    monkeypatch.setattr(rollback, 'run', lambda *a: '')
    monkeypatch.setattr(rollback.time, 'sleep', waits.append)
    monkeypatch.setattr(rollback, 'public_health', lambda *a: checks.append(a))
    rollback.execute(proposed, before, {}, health_url='fixture')
    assert waits == [5] and checks == [('fixture', sha(5))]


def test_failed_candidate_need_not_be_certified_to_return_to_verified_target():
    data = fixture()
    next(c for c in data['containers'] if c['service'] == 'backend')['health'] = 'unhealthy'
    result = rollback.plan(data, PREFIX, [sha(4), sha(5)], sha(6), sha(5))
    assert result['target'] == sha(5)
    assert result['current_was_verified'] is False

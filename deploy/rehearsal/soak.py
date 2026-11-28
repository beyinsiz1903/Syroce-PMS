"""Bounded read soak inside the isolated backend. No live endpoint or writes."""
import concurrent.futures
import json
import math
import os
import threading
import time
from collections import Counter
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import psutil

TENANT = 'fixture-recovery-tenant'
BASE = 'http://127.0.0.1:8001'


def call(path, token=None, body=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(BASE + path, data=json.dumps(body).encode() if body else None, headers=headers)
    with urlopen(request, timeout=15) as response:
        assert response.status == 200
        return json.load(response)


def folio_ok(row):
    return (row['folio']['tenant_id'] == TENANT and row['balance'] == 120
            and len(row['charges']) == 1 and sum(c['total'] for c in row['charges']) == 120
            and len(row['payments']) == 0)


def application_rss():
    total = 0
    for process in psutil.process_iter(['pid', 'cmdline', 'memory_info']):
        try:
            if process.pid != os.getpid() and any('uvicorn' in value for value in process.info['cmdline'] or []):
                total += process.info['memory_info'].rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total or None


def main():
    assert os.environ['DB_NAME'] == 'rollback_rehearsal'
    assert urlsplit(os.environ['MONGO_URL']).hostname == 'rehearsal-mongo'
    duration = int(os.environ.get('REHEARSAL_SOAK_SECONDS', '1800'))
    assert 60 <= duration <= 1800
    token = call('/api/auth/login', body={'email': 'recovery.operator@example.com',
                 'password': 'SyntheticRecoveryFixture-Only-29'})['access_token']
    for _ in range(8):
        assert folio_ok(call('/api/folio/fixture-recovery-folio', token))
    initial_rss = application_rss()
    started = time.monotonic()
    deadline = started + duration
    stop = threading.Event()
    def worker():
        latency, errors = [], Counter()
        while time.monotonic() < deadline and not stop.is_set():
            began = time.monotonic()
            try:
                row = call('/api/folio/fixture-recovery-folio', token)
                if not folio_ok(row):
                    raise AssertionError('Financial/tenant read invariant failed')
                latency.append((time.monotonic() - began) * 1000)
            except Exception as error:
                errors[type(error).__name__] += 1
                stop.set()
            stop.wait(max(0, 1.0 - (time.monotonic() - began)))
        return latency, errors
    samples = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(worker) for _ in range(4)]
        while not all(f.done() for f in futures):
            samples.append(application_rss())
            if stop.wait(5):
                break
        results = [future.result() for future in futures]
    latency = sorted(value for row, _ in results for value in row)
    errors = sum((counter for _, counter in results), Counter())
    def percentile(percent):
        return round(latency[max(0, math.ceil(len(latency) * percent) - 1)], 3) if latency else None
    memory = [sample for sample in samples if sample is not None]
    passed = not errors and len(latency) >= duration * 2
    result = {'status': 'passed' if passed else 'failed', 'scope': 'isolated backend HTTP reads; not public UI or multi-day production soak',
        'planned_seconds': duration, 'elapsed_seconds': round(time.monotonic() - started, 3),
        'concurrent_clients': 4, 'maximum_target_requests_per_second': 4, 'successful_reads': len(latency),
        'error_types': dict(errors), 'p50_ms': percentile(0.5), 'p95_ms': percentile(0.95), 'p99_ms': percentile(0.99),
        'uvicorn_rss_initial_bytes': initial_rss, 'uvicorn_rss_final_bytes': application_rss(),
        'uvicorn_rss_max_sampled_bytes': max(memory) if memory else None, 'rss_sample_interval_seconds': 5,
        'latency_or_memory_SLO_certified': False, 'PMS_financial_writes': 0}
    print(json.dumps(result))
    assert passed, 'Read soak failed or achieved too few successful reads'


if __name__ == '__main__':
    main()

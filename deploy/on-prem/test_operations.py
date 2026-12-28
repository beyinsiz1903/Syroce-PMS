import base64
import hashlib
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from ops_panel import auth_scope, snapshot
from ops_state import Incidents, write_json
from ops_watch import backup_status, check_site, jobs_status, may_recover


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = Path(self.directory.name) / "state.json"
        self.state = Incidents(path, hotel_after=90, founder_after=300, retry_after=300)
        self.settings = {"state": str(path), "sites": {
            "a": {"name": "Otel A", "backup": {}}, "b": {"name": "Otel B", "backup": {}}}}

    def test_site_scope_and_sustained_backup_failure(self):
        self.state.observe("a", "backup", (False, "Başarısız"), 10)
        self.assertFalse(self.state.escalate(10))
        self.state.save(10)
        self.assertEqual(len(snapshot(self.settings, "a")["events"]), 1)
        self.assertFalse(snapshot(self.settings, "b")["events"])
        self.assertFalse(snapshot(self.settings, "*")["events"])
        self.assertFalse(self.state.escalate(309))
        raised = self.state.escalate(310)
        self.assertEqual(raised[0]["site"], "a")
        self.assertFalse(self.state.escalate(311))
        self.state.observe("a", "backup", (True, "Hazır"), 320)
        self.state.save(320)
        self.assertEqual(snapshot(self.settings, "*")["events"][0]["resolved"], 320)

    def test_quick_repair_is_recorded_without_alert(self):
        for at in (0, 15, 30):
            self.state.observe("a", "local", (False, "Bağlantı kurulamadı"), at)
        self.assertTrue(self.state.may_repair("a", "local", 30))
        self.state.attempt("a", "local", 30)
        self.assertFalse(self.state.may_repair("a", "local", 45))
        self.state.observe("a", "local", (True, "Hazır"), 45)
        self.assertIsNone(self.state.data["history"][0]["hotel_at"])
        self.assertFalse(self.state.escalate(45))

    def test_repeated_failure_calls_founder_early(self):
        for at in (0, 15, 30):
            self.state.observe("a", "local", (False, "Kesinti"), at)
        self.state.observe("a", "local", (True, "Hazır"), 40)
        for at in (100, 115, 130):
            self.state.observe("a", "local", (False, "Kesinti"), at)
        self.assertEqual(self.state.escalate(130)[0]["escalation"], "Son 24 saatte tekrarlandı")

    def test_more_than_one_hotel_escalates(self):
        for site in ("a", "b"):
            self.state.observe(site, "backup", (False, "Başarısız"), 100)
        self.assertEqual({x["site"] for x in self.state.escalate(100)}, {"a", "b"})

    def test_latest_backup_failure_and_recovery(self):
        path = Path(self.directory.name)
        archive = path / "2026-12-15T150000-123456.tar.age"
        archive.write_bytes(b"example")
        status = path / "result.json"
        options = {"directory": str(path), "status_file": str(status)}
        now = time.time()
        self.assertTrue(backup_status(options, now)[0])
        write_json(status, {"status": "failed", "at": now + 1})
        self.assertFalse(backup_status(options, now + 1)[0])
        write_json(status, {"status": "completed", "at": now + 2})
        self.assertTrue(backup_status(options, now + 2)[0])

    def test_only_confirmed_tunnel_failure_can_restart_live_connector(self):
        site = {"repair": {"launch_agent": "com.syroce.central-pilot.tunnel"}}
        self.assertTrue(may_recover(site, "public", (False, "Cloudflare 1033"), {"local": (True, "Hazır")}))
        self.assertFalse(may_recover(site, "public", (False, "HTTP 502"), {"local": (True, "Hazır")}))
        self.assertFalse(may_recover(site, "public", (False, "Cloudflare 1033"), {"local": (False, "Kesinti")}))

    def jobs(self, states, finished, now=1_800_000_000, code=0):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(finished)) + ".123456789Z"
        log = f"{stamp} Task x[1] succeeded in 0.01s: {{}}\n{stamp} Task y[2] received\n" if finished else "başladı\n"
        answers = [subprocess.CompletedProcess([], code, states, ""), subprocess.CompletedProcess([], 0, log, None)]
        with patch("ops_watch.subprocess.run", side_effect=answers):
            return jobs_status({"context": "c", "project": "p"}, now)

    def test_scheduled_jobs_must_run_and_finish(self):
        now, good = 1_800_000_000, "running healthy\nrunning healthy\n"
        self.assertTrue(self.jobs(good, now - 5)[0])
        self.assertTrue(self.jobs("running starting\nrunning healthy\n", now - 5)[0])
        self.assertEqual(self.jobs("restarting unhealthy\nrunning healthy\n", now - 5), (False, "Zamanlayıcı çalışmıyor"))
        self.assertEqual(self.jobs("running healthy\nexited unhealthy\n", now - 5), (False, "İşçi çalışmıyor"))
        self.assertFalse(self.jobs("running healthy\n", now - 5, code=1)[0])
        self.assertFalse(self.jobs(good, now - 901)[0])
        self.assertFalse(self.jobs(good, None)[0])

    def test_stopped_jobs_alert_only_while_pms_is_up_and_never_restart_services(self):
        site = {"local": {}, "jobs": {}, "repair": {"file": "x"}}
        with patch("ops_watch.health", return_value=(False, "Kesinti")), patch("ops_watch.jobs_status") as jobs:
            self.assertNotIn("jobs", check_site(site, 0))
            jobs.assert_not_called()
        failed = (False, "Zamanlayıcı çalışmıyor")
        self.assertFalse(may_recover(site, "jobs", failed, {"local": (True, "Hazır")}))
        self.settings["sites"]["a"]["jobs"] = {}
        for at in (0, 15, 90):
            self.state.observe("a", "jobs", failed, at)
        self.state.escalate(90)
        self.state.save(90)
        view = snapshot(self.settings, "a")
        self.assertEqual(view["events"][0]["title"], "Zamanlanmış işler durdu")
        self.assertIn("Zamanlanmış işler", [check["name"] for check in view["sites"][0]["checks"]])
        self.assertEqual(self.state.escalate(300)[0]["kind"], "jobs")

    def test_credentials_are_scoped(self):
        accounts = {"a": {"site": "a", "digest": hashlib.sha256(b"random-secret").hexdigest()}}
        header = "Basic " + base64.b64encode(b"a:random-secret").decode()
        self.assertEqual(auth_scope(header, accounts), "a")
        self.assertIsNone(auth_scope("Basic ???", accounts))

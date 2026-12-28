"""Persist operational incidents and decide when to alert each audience."""

import json
import os
from pathlib import Path
import tempfile
import uuid


SIGNALS = {
    "local": "PMS erişimi kesildi",
    "public": "Dış erişim kesildi",
    "jobs": "Zamanlanmış işler durdu",
    "backup": "Şifreli yedek alınamadı",
}
DAY = 86400


def write_json(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Incidents:
    def __init__(self, path, *, hotel_after, founder_after, retry_after):
        self.path = Path(path)
        self.data = (json.loads(self.path.read_text()) if self.path.exists()
                     else {"current": {}, "history": [], "checks": {}, "updated": None})
        self.hotel_after = hotel_after
        self.founder_after = founder_after
        self.retry_after = retry_after

    def observe(self, site, kind, result, now):
        if result is None:
            return
        ok, detail = result
        key = f"{site}:{kind}"
        self.data["checks"][key] = {"ok": ok, "detail": detail, "at": now}
        current = self.data["current"]
        if ok:
            event = current.pop(key, None)
            if event:
                event["resolved"] = now
                self.data["history"].append(event)
            return
        if key not in current:
            current[key] = {"id": uuid.uuid4().hex, "site": site, "kind": kind, "started": now,
                            "failures": 0, "detail": detail, "repair_at": None,
                            "hotel_at": None, "founder_at": None}
        event = current[key]
        event["failures"] += 1
        event["detail"] = detail

    def maintenance(self, site, now):
        for kind in SIGNALS:
            key = f"{site}:{kind}"
            event = self.data["current"].pop(key, None)
            if event:
                event.update(resolved=now, resolution="maintenance")
                self.data["history"].append(event)
            if key in self.data["checks"]:
                self.data["checks"][key] = {"ok": None, "detail": "Planlı bakım", "at": now}

    def may_repair(self, site, kind, now):
        event = self.data["current"].get(f"{site}:{kind}")
        return bool(event and event["failures"] >= 3 and
                    (event["repair_at"] is None or now - event["repair_at"] >= self.retry_after))

    def attempt(self, site, kind, now):
        self.data["current"][f"{site}:{kind}"]["repair_at"] = now

    def escalate(self, now):
        current = list(self.data["current"].values())
        for event in current:
            overdue = now - event["started"] >= self.hotel_after
            repeated = event["failures"] >= 3 and self.repeated(event, now)
            if event["hotel_at"] is None and (event["kind"] == "backup" or overdue and event["failures"] >= 2 or repeated):
                event["hotel_at"] = now
        raised = []
        for event in current:
            if event["hotel_at"] is None or event["founder_at"] is not None:
                continue
            reason = self.founder_reason(event, current, now)
            if reason:
                event.update(founder_at=now, escalation=reason)
                raised.append(event.copy())
        return raised

    def founder_reason(self, event, current, now):
        if now - event["started"] >= self.founder_after:
            return "Sorun devam ediyor"
        same_kind_sites = {other["site"] for other in current
                           if other["kind"] == event["kind"] and other["hotel_at"] is not None}
        if len(same_kind_sites) > 1:
            return "Birden fazla tesis etkilendi"
        if self.repeated(event, now):
            return "Son 24 saatte tekrarlandı"
        return ""

    def repeated(self, event, now):
        return any(other["site"] == event["site"] and other["kind"] == event["kind"]
                   and (other["hotel_at"] is not None or other["failures"] >= 3)
                   and other.get("resolution") != "maintenance" and now - other["resolved"] < DAY
                   for other in self.data["history"])

    def save(self, now):
        self.data["updated"] = now
        self.data["history"] = [row for row in self.data["history"] if now - row["resolved"] < 30 * DAY]
        write_json(self.path, self.data)

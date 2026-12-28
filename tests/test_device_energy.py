"""Tests for device-reported power/energy on bulb-1, tv-1, and curtain-1."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from smart_home_energy.core.config import HemsSettings, Settings
from smart_home_energy.core.domain import TAIPEI, Tariff, decode, encode
from smart_home_energy.core.tariffs import _safe_segment_cost, device_usage_summary, household_estimate, metered_segments
from smart_home_energy.devices.ac.domain import ACConstraints, make_ac_plan
from smart_home_energy.devices.ac.service import ACState
from smart_home_energy.devices.bulb.domain import BulbCommand, BulbState, power_w as bulb_power_w
from smart_home_energy.devices.bulb.service import VirtualBulb
from smart_home_energy.devices.curtain.domain import CurtainCommand, CurtainState, power_w as curtain_power_w
from smart_home_energy.devices.curtain.service import VirtualCurtain
from smart_home_energy.devices.tv.domain import TVCommand, TVState, power_w as tv_power_w
from smart_home_energy.devices.tv.service import VirtualTV
from smart_home_energy.devices.washer.service import DeviceState, WasherTransport
from smart_home_energy.http_api.app import create_app
from smart_home_energy.storage.repository import Repository


class DeviceEnergyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo = Repository(self.base / "hems.sqlite3")
        self.real = datetime(2026, 10, 18, 6, 0, 0, tzinfo=UTC)

    def tearDown(self):
        self.tmp.cleanup()

    def test_power_models_boundaries(self):
        # Bulb: off=0.3W, max brightness=9.0W, partial brightness scales linearly
        self.assertAlmostEqual(bulb_power_w(BulbState("b", 0, self.real, power=False, level=254)), 0.3)
        self.assertAlmostEqual(bulb_power_w(BulbState("b", 0, self.real, power=True, level=254)), 9.0)
        self.assertAlmostEqual(bulb_power_w(BulbState("b", 0, self.real, power=True, level=127)), 0.3 + 8.7 * 127 / 254)

        # TV: off=0.5W, stopped/paused=55W + audio, playing=80W + audio, muted=no audio
        self.assertAlmostEqual(tv_power_w(TVState("b", 0, self.real, power=False, volume=100, muted=False, playback="playing")), 0.5)
        self.assertAlmostEqual(tv_power_w(TVState("b", 0, self.real, power=True, volume=40, muted=False, playback="stopped")), 57.0)
        self.assertAlmostEqual(tv_power_w(TVState("b", 0, self.real, power=True, volume=40, muted=True, playback="paused")), 55.0)
        self.assertAlmostEqual(tv_power_w(TVState("b", 0, self.real, power=True, volume=100, muted=False, playback="playing")), 85.0)
        self.assertAlmostEqual(tv_power_w(TVState("b", 0, self.real, power=True, volume=100, muted=True, playback="playing")), 80.0)

        # Curtain: stopped=0.5W, moving/transitioning=30W
        self.assertAlmostEqual(curtain_power_w(CurtainState("b", 0, self.real, status="stopped", transitioning=False)), 0.5)
        self.assertAlmostEqual(curtain_power_w(CurtainState("b", 0, self.real, status="moving", transitioning=True)), 30.0)

    def test_virtual_bulb_energy_accumulation_restart_and_downtime_cap(self):
        dev_repo = Repository(self.base / "bulb.sqlite3")
        bulb = VirtualBulb(dev_repo, real=self.real)
        self.assertAlmostEqual(bulb.state.power_w, 0.3)
        self.assertEqual(bulb.state.energy_kwh, 0.0)

        # Turn on at 100% immediately
        t1 = self.real + timedelta(seconds=10)
        res = bulb.handle(
            BulbCommand("c1", "a1", "set", bulb.state.boot_id, 0, 1, t1 + timedelta(seconds=30), "auth", power=True, level=254, duration_seconds=0),
            real=t1,
        )
        self.assertTrue(res.accepted)
        self.assertAlmostEqual(bulb.state.power_w, 9.0)
        expected_kwh = 0.3 * 10 / 3_600_000
        self.assertAlmostEqual(bulb.state.energy_kwh, expected_kwh)

        # Tick 30 seconds at 9.0 W
        t2 = t1 + timedelta(seconds=30)
        state = bulb.tick(real=t2)
        expected_kwh += 9.0 * 30 / 3_600_000
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(state.power_w, 9.0)

        # Long gap (> 60s) should NOT integrate fake downtime energy
        t3 = t2 + timedelta(seconds=120)
        state = bulb.tick(real=t3)
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)

        # Restart retains accumulated energy_kwh and recalculates power_w
        restarted = VirtualBulb(dev_repo, real=t3 + timedelta(seconds=5))
        self.assertAlmostEqual(restarted.state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(restarted.state.power_w, 9.0)

    def test_virtual_tv_energy_accumulation_restart_and_downtime_cap(self):
        dev_repo = Repository(self.base / "tv.sqlite3")
        tv = VirtualTV(dev_repo, real=self.real)
        self.assertAlmostEqual(tv.state.power_w, 0.5)

        t1 = self.real + timedelta(seconds=10)
        res = tv.handle(
            TVCommand("c1", "a1", "set", tv.state.boot_id, 0, 1, t1 + timedelta(seconds=30), "auth", power=True, volume=40, muted=False, playback="playing"),
            real=t1,
        )
        self.assertTrue(res.accepted)
        self.assertAlmostEqual(tv.state.power_w, 82.0)
        expected_kwh = 0.5 * 10 / 3_600_000
        self.assertAlmostEqual(tv.state.energy_kwh, expected_kwh)

        t2 = t1 + timedelta(seconds=60)
        state = tv.tick(real=t2)
        expected_kwh += 82.0 * 60 / 3_600_000
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)

        # Gap > 60s ignored
        t3 = t2 + timedelta(seconds=61)
        state = tv.tick(real=t3)
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)

        restarted = VirtualTV(dev_repo, real=t3 + timedelta(seconds=2))
        self.assertAlmostEqual(restarted.state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(restarted.state.power_w, 82.0)

    def test_virtual_curtain_energy_accumulation_restart_and_downtime_cap(self):
        dev_repo = Repository(self.base / "curtain.sqlite3")
        curtain = VirtualCurtain(dev_repo, real=self.real)
        self.assertAlmostEqual(curtain.state.power_w, 0.5)

        t1 = self.real + timedelta(seconds=10)
        res = curtain.handle(
            CurtainCommand("c1", "a1", "set", curtain.state.boot_id, 0, 1, t1 + timedelta(seconds=30), "auth", target_position=100.0, duration_seconds=10.0),
            real=t1,
        )
        self.assertTrue(res.accepted)
        self.assertAlmostEqual(curtain.state.power_w, 30.0)
        expected_kwh = 0.5 * 10 / 3_600_000
        self.assertAlmostEqual(curtain.state.energy_kwh, expected_kwh)

        # Mid-move 5s at 30W
        t2 = t1 + timedelta(seconds=5)
        state = curtain.tick(real=t2)
        expected_kwh += 30.0 * 5 / 3_600_000
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(state.power_w, 30.0)

        # Finish move after another 5s at 30W -> stops and drops to 0.5W
        t3 = t2 + timedelta(seconds=5)
        state = curtain.tick(real=t3)
        expected_kwh += 30.0 * 5 / 3_600_000
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(state.power_w, 0.5)

        # Gap > 60s ignored
        t4 = t3 + timedelta(seconds=90)
        state = curtain.tick(real=t4)
        self.assertAlmostEqual(state.energy_kwh, expected_kwh)

        restarted = VirtualCurtain(dev_repo, real=t4 + timedelta(seconds=2))
        self.assertAlmostEqual(restarted.state.energy_kwh, expected_kwh)
        self.assertAlmostEqual(restarted.state.power_w, 0.5)

    def test_save_device_records_device_energy_skips_negative_and_no_task_duplication(self):
        # Non-task device (bulb-1): positive delta recorded, negative delta skipped
        s1 = BulbState("b1", 1, self.real, power=True, level=254, power_w=9.0, energy_kwh=0.1)
        self.repo.save_device(s1)
        self.assertEqual(len(self.repo.records("device_energy")), 0)

        s2 = BulbState("b1", 2, self.real + timedelta(seconds=60), power=True, level=254, power_w=9.0, energy_kwh=0.25)
        self.repo.save_device(s2)
        rows = self.repo.records("device_energy")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["device_id"], "bulb-1")
        self.assertAlmostEqual(rows[0]["energy_kwh"], 0.15)

        # DB reset on device causes negative delta -> skipped
        s3 = BulbState("b2", 1, self.real + timedelta(seconds=120), power=True, level=254, power_w=9.0, energy_kwh=0.01)
        self.repo.save_device(s3)
        self.assertEqual(len(self.repo.records("device_energy")), 1)

        # Washer/AC task energy goes only to energy_segments, NOT device_energy
        clock = self.repo.clock()
        ac1 = ACState("ac-boot", 1, self.real, self.real, clock.clock_id, status="running", task_id="t1", run_id="r1", power_w=600, energy_kwh=0.1)
        self.repo.save_device(ac1)
        ac2 = replace(ac1, sequence=2, observed_at=self.real + timedelta(minutes=10), logical_at=self.real + timedelta(minutes=10), energy_kwh=0.2)
        self.repo.save_device(ac2)
        w1 = DeviceState("w-boot", 1, self.real, self.real, clock.clock_id, status="running", task_id="t2", run_id="r2", power_w=200, energy_kwh=0.05)
        self.repo.save_device(w1)
        w2 = replace(w1, sequence=2, observed_at=self.real + timedelta(minutes=10), logical_at=self.real + timedelta(minutes=10), energy_kwh=0.15)
        self.repo.save_device(w2)

        self.assertEqual(len(self.repo.records("device_energy")), 1)
        self.assertEqual(len(self.repo.records("energy_segments")), 2)

    def test_household_estimate_includes_tasks_and_metered_devices(self):
        clock = self.repo.clock()
        start = (clock.now() + timedelta(minutes=10)).astimezone(TAIPEI)
        c = ACConstraints(start, start + timedelta(hours=1))
        task = self.repo.create_ac_task(c, Tariff())
        task = self.repo.propose_ac(task.task_id, task.version, make_ac_plan(c, 30, task.tariff, clock.clock_id))
        task = self.repo.approve_ac(task.task_id, task.version)

        # Add metered TV usage: 0.5 kWh over 1 hour
        t0 = start.astimezone(UTC)
        self.repo.save_device(TVState("tv-b", 1, t0, power=True, playback="playing", power_w=80.0, energy_kwh=0.0))
        self.repo.save_device(TVState("tv-b", 2, t0 + timedelta(hours=1), power=True, playback="playing", power_w=80.0, energy_kwh=0.5))

        flat = Tariff(peak=8.0, offpeak=8.0)
        expected = (task.ac_plan.energy_kwh + 0.5) * 8.0
        self.assertAlmostEqual(household_estimate(self.repo, flat, now=t0), expected)

        # One hour of usage lands in at most two hourly buckets, preserving total kWh
        segs = metered_segments(self.repo)
        self.assertIn(len(segs), (1, 2))
        self.assertTrue(all(seconds == 3600.0 for _, seconds, _ in segs))
        self.assertAlmostEqual(sum(seconds * power / 3_600_000 for _, seconds, power in segs), 0.5)

        summary = {item["device_id"]: item for item in device_usage_summary(self.repo, flat, now=t0 + timedelta(hours=2))}
        self.assertAlmostEqual(summary["tv-1"]["power_w"], 80.0)
        self.assertAlmostEqual(summary["tv-1"]["today_kwh"], 0.5)
        self.assertAlmostEqual(summary["tv-1"]["today_cost"], 4.0)
        self.assertAlmostEqual(summary["ac-1"]["today_kwh"], task.ac_plan.energy_kwh)

    def test_legacy_meta_decode_and_mqtt_strict_fields(self):
        # Legacy payloads without power_w / energy_kwh still decode with defaults 0.0
        legacy_bulb = {
            "boot_id": "b", "sequence": 1, "observed_at": self.real.isoformat(),
            "state_version": 0, "generation": 0, "power": True, "level": 200, "mired": 300,
            "transitioning": False, "last_command_id": None, "action_id": None, "fault": None,
            "device_id": "bulb-1", "protocol_version": 2,
        }
        decoded_bulb = decode(BulbState, legacy_bulb)
        self.assertEqual(decoded_bulb.power_w, 0.0)
        self.assertEqual(decoded_bulb.energy_kwh, 0.0)

        legacy_tv = {
            "boot_id": "b", "sequence": 1, "observed_at": self.real.isoformat(),
            "state_version": 0, "generation": 0, "power": True, "volume": 30, "muted": False,
            "input": "HDMI1", "playback": "playing", "last_command_id": None, "action_id": None,
            "fault": None, "device_id": "tv-1", "protocol_version": 2,
        }
        decoded_tv = decode(TVState, legacy_tv)
        self.assertEqual(decoded_tv.power_w, 0.0)
        self.assertEqual(decoded_tv.energy_kwh, 0.0)

        legacy_curtain = {
            "boot_id": "b", "sequence": 1, "observed_at": self.real.isoformat(),
            "state_version": 0, "generation": 0, "position": 50.0, "target": 50.0,
            "status": "stopped", "duration_seconds": 2.0, "transitioning": False,
            "last_command_id": None, "action_id": None, "fault": None,
            "device_id": "curtain-1", "protocol_version": 2,
        }
        decoded_curtain = decode(CurtainState, legacy_curtain)
        self.assertEqual(decoded_curtain.power_w, 0.0)
        self.assertEqual(decoded_curtain.energy_kwh, 0.0)

        # MQTT strict field comparison passes for encoded states with new fields
        settings = Settings.from_env()
        for device_id, state in (
            ("bulb-1", BulbState("b", 1, self.real, power=True, power_w=9.0, energy_kwh=0.01)),
            ("tv-1", TVState("b", 1, self.real, power=True, playback="playing", power_w=81.25, energy_kwh=0.05)),
            ("curtain-1", CurtainState("b", 1, self.real, status="moving", transitioning=True, power_w=30.0, energy_kwh=0.002)),
        ):
            transport = WasherTransport(settings, "hems/test", "control", device_id)
            msg = SimpleNamespace(
                topic=f"hems/test/devices/{device_id}/state",
                payload=json.dumps(encode(state)).encode("utf-8"),
                retain=False,
            )
            transport._message(None, None, msg)
            received = list(transport.drain())
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0][0], "state")
            self.assertEqual(received[0][1], state)

    def test_energy_api_exposes_devices_and_total_power(self):
        now = datetime.now(UTC)
        self.repo.save_device(BulbState("b", 1, now - timedelta(seconds=10), power=True, level=254, power_w=9.0, energy_kwh=0.0))
        self.repo.save_device(BulbState("b", 2, now, power=True, level=254, power_w=9.0, energy_kwh=0.01))
        self.repo.save_device(TVState("t", 1, now, power=True, playback="playing", volume=20, power_w=81.0, energy_kwh=0.02))
        self.repo.save_device(CurtainState("c", 1, now, status="moving", transitioning=True, power_w=30.0, energy_kwh=0.005))

        hems = replace(HemsSettings.from_env(), database=str(self.base / "hems.sqlite3"), device_database=str(self.base / "dev.sqlite3"))
        client = TestClient(create_app(self.repo, hems))
        resp = client.get("/api/energy")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertAlmostEqual(body["total_power_w"], 120.0)
        by_id = {d["device_id"]: d for d in body["devices"]}
        self.assertEqual(set(by_id), {"ac-1", "washer-1", "bulb-1", "tv-1", "curtain-1", "fan-1", "fan-2", "robot-vacuum-1"})
        self.assertAlmostEqual(by_id["bulb-1"]["power_w"], 9.0)
        self.assertAlmostEqual(by_id["bulb-1"]["today_kwh"], 0.01)
        self.assertAlmostEqual(by_id["tv-1"]["power_w"], 81.0)
        self.assertAlmostEqual(by_id["curtain-1"]["power_w"], 30.0)


    def test_device_energy_is_bucketed_hourly(self):
        # Two hours of frequent bulb reports at 9 W stay within three hourly rows
        start = datetime(2026, 10, 18, 5, 30, 0, tzinfo=UTC)
        step = 10
        for i, second in enumerate(range(0, 2 * 3600 + 1, step)):
            energy = 9.0 * second / 3_600_000
            self.repo.save_device(BulbState("b", i + 1, start + timedelta(seconds=second), power=True, power_w=9.0, energy_kwh=energy))
        rows = self.repo.records("device_energy", limit=100)
        self.assertEqual(len(rows), 3)
        self.assertEqual(sorted(r["bucket_start"] for r in rows),
                         ["2026-10-18T05:00:00+00:00", "2026-10-18T06:00:00+00:00", "2026-10-18T07:00:00+00:00"])
        self.assertAlmostEqual(sum(r["energy_kwh"] for r in rows), 9.0 * 2 / 1000)
        by_bucket = {r["bucket_start"]: r["energy_kwh"] for r in rows}
        self.assertAlmostEqual(by_bucket["2026-10-18T06:00:00+00:00"], 0.009)

    def test_delta_spanning_hour_boundary_is_split_by_time(self):
        start = datetime(2026, 10, 18, 5, 45, 0, tzinfo=UTC)
        self.repo.save_device(TVState("t", 1, start, power=True, power_w=80.0, energy_kwh=0.0))
        self.repo.save_device(TVState("t", 2, start + timedelta(minutes=30), power=True, power_w=80.0, energy_kwh=0.04))
        by_bucket = {r["bucket_start"]: r["energy_kwh"] for r in self.repo.records("device_energy")}
        self.assertAlmostEqual(by_bucket["2026-10-18T05:00:00+00:00"], 0.02)
        self.assertAlmostEqual(by_bucket["2026-10-18T06:00:00+00:00"], 0.02)

    def test_future_task_not_counted_today_and_old_metered_not_in_household(self):
        clock = self.repo.clock()
        start = (clock.now() + timedelta(minutes=10)).astimezone(TAIPEI)
        c = ACConstraints(start, start + timedelta(hours=1))
        task = self.repo.create_ac_task(c, Tariff())
        task = self.repo.propose_ac(task.task_id, task.version, make_ac_plan(c, 30, task.tariff, clock.clock_id))
        self.repo.approve_ac(task.task_id, task.version)
        flat = Tariff(peak=8.0, offpeak=8.0)
        # Viewed from the day before, the approved task is tomorrow's load
        summary = {i["device_id"]: i for i in device_usage_summary(self.repo, flat, now=start - timedelta(days=1))}
        self.assertEqual(summary["ac-1"]["today_kwh"], 0)

        # Metered usage from ~40 days ago is outside the current month
        old = datetime.now(UTC) - timedelta(days=40)
        self.repo.save_device(BulbState("b", 1, old, power=True, power_w=9.0, energy_kwh=0.0))
        self.repo.save_device(BulbState("b", 2, old + timedelta(minutes=10), power=True, power_w=9.0, energy_kwh=0.5))
        with_task = household_estimate(self.repo, flat)
        self.assertAlmostEqual(with_task, task.ac_plan.energy_kwh * 8.0)

    def test_unpriceable_cost_is_none(self):
        official = SimpleNamespace(official={"baseline_kwh": {}, "plan": "residential"})
        seg = [(datetime(2026, 10, 18, 6, 0, tzinfo=UTC), 3600.0, 100.0)]
        self.assertIsNone(_safe_segment_cost(official, seg))
        self.assertEqual(_safe_segment_cost(official, []), 0.0)


    def test_stale_state_does_not_double_count(self):
        t = datetime(2026, 10, 18, 6, 0, 0, tzinfo=UTC)
        self.repo.save_device(BulbState("b", 10, t, power=True, power_w=9.0, energy_kwh=1.00))
        self.repo.save_device(BulbState("b", 11, t + timedelta(seconds=10), power=True, power_w=9.0, energy_kwh=1.10))
        # A late, out-of-order report from the same boot must not add energy
        self.repo.save_device(BulbState("b", 9, t - timedelta(seconds=1), power=True, power_w=9.0, energy_kwh=0.90))
        total = sum(r["energy_kwh"] for r in self.repo.records("device_energy"))
        self.assertAlmostEqual(total, 0.10)
        # ...nor make the next report's delta be measured from the older counter
        self.repo.save_device(BulbState("b", 12, t + timedelta(seconds=20), power=True, power_w=9.0, energy_kwh=1.20))
        total = sum(r["energy_kwh"] for r in self.repo.records("device_energy"))
        self.assertAlmostEqual(total, 0.20)

    def test_long_hems_outage_spreads_at_most_one_day(self):
        t = datetime(2026, 8, 1, 0, 0, 0, tzinfo=UTC)
        self.repo.save_device(TVState("t", 1, t, power=True, power_w=80.0, energy_kwh=0.10))
        later = t + timedelta(days=60)
        self.repo.save_device(TVState("t", 2, later, power=True, power_w=80.0, energy_kwh=0.11))
        rows = self.repo.records("device_energy", limit=1000)
        self.assertLessEqual(len(rows), 25)
        self.assertTrue(all(r["bucket_start"] >= (later - timedelta(hours=24)).replace(minute=0).isoformat() for r in rows))
        self.assertAlmostEqual(sum(r["energy_kwh"] for r in rows), 0.01)

    def test_metered_segments_prorates_unaligned_bounds(self):
        t = datetime(2026, 10, 18, 5, 0, 0, tzinfo=UTC)
        self.repo.save_device(BulbState("b", 1, t, power=True, power_w=9.0, energy_kwh=0.0))
        self.repo.save_device(BulbState("b", 2, t + timedelta(hours=1), power=True, power_w=9.0, energy_kwh=0.04))
        segs = metered_segments(self.repo, since=t + timedelta(minutes=30, microseconds=1))
        self.assertAlmostEqual(sum(sec * pw / 3_600_000 for _, sec, pw in segs), 0.02, places=6)

    def test_legacy_device_energy_schema_is_rebuilt(self):
        import sqlite3
        path = self.base / "legacy.sqlite3"
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE device_energy(device_id TEXT, boot_id TEXT, sequence INTEGER, start TEXT, end TEXT, energy_kwh REAL, PRIMARY KEY(device_id,boot_id,sequence))")
            db.execute("INSERT INTO device_energy VALUES ('bulb-1','b',1,'2026-10-18T06:00:00+00:00','2026-10-18T06:00:01+00:00',0.001)")
            db.commit()
        finally:
            db.close()
        repo = Repository(path)
        with repo.transaction() as db:
            columns = {r[1] for r in db.execute("PRAGMA table_info(device_energy)")}
        self.assertEqual(columns, {"device_id", "bucket_start", "energy_kwh", "updated"})

    def test_energy_api_reports_null_when_unpriceable(self):
        from unittest import mock
        hems = replace(HemsSettings.from_env(), database=str(self.base / "hems.sqlite3"), device_database=str(self.base / "dev.sqlite3"))
        client = TestClient(create_app(self.repo, hems))
        row = {"device_id": "bulb-1", "power_w": 9.0, "today_kwh": 0.1, "today_cost": None, "month_kwh": 0.2, "month_cost": None}
        with mock.patch("smart_home_energy.core.tariffs.device_usage_summary", return_value=[row]):
            body = client.get("/api/energy").json()
        self.assertIsNone(body["incremental_cost"])
        self.assertIsNone(body["devices"][0]["month_cost"])
        # A tariff error inside household_estimate must not turn into an HTTP 500
        with mock.patch("smart_home_energy.core.tariffs.household_estimate", side_effect=ValueError("calendar")):
            resp = client.get("/api/energy")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.json()["incremental_cost"])


if __name__ == "__main__":
    unittest.main()

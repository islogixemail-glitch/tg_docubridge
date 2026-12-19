# -*- coding: utf-8 -*-
"""Neon Free (scale-to-zero): /health without DB, rare background loops,
quiet-hours DB skip, idle pool connections closed, stale ones replaced."""
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import test_ads_start_help  # noqa: F401  (sets SKIP_STARTUP env, imports app)
import docubridge_db_pool_a as pa
import docubridge_handlers as h
import docubridge_notify as nt
import docubridge_notify_cfg as ncfg
import docubridge_reminders as rem
import docubridge_sheets as sh
import rt_harness as rt
from test_perf_db import RealPoolBase


class TestHealthNoDb(unittest.TestCase):
    def _get(self, path):
        with mock.patch.object(h, "db_ping", return_value=True) as ping, \
                mock.patch.object(pa, "get_conn") as gc, \
                mock.patch.object(h, "reminder_health", return_value="alive"), \
                mock.patch.object(h, "startup_status", return_value={"tables": True, "webhook": True}):
            r = h.app.test_client().get(path)
        return r, ping, gc

    def test_default_health_makes_zero_db_calls(self):
        r, ping, gc = self._get("/health")
        self.assertEqual(r.status_code, 200)
        ping.assert_not_called(); gc.assert_not_called()
        body = r.get_json()
        self.assertEqual(body["db"], "skipped")
        self.assertTrue(body["ok"])
        for k in ("reminders", "webhook", "tables", "sheets", "notify", "pid"):
            self.assertIn(k, body)

    def test_explicit_db_flag_checks_db(self):
        r, ping, _ = self._get("/health?db=1")
        ping.assert_called_once_with()
        self.assertIs(r.get_json()["db"], True)

    def test_explicit_db_down_is_503(self):
        with mock.patch.object(h, "db_ping", return_value=False), \
                mock.patch.object(h, "reminder_health", return_value="alive"), \
                mock.patch.object(h, "startup_status", return_value={"tables": True, "webhook": True}):
            self.assertEqual(h.app.test_client().get("/health?db=1").status_code, 503)
            self.assertEqual(h.app.test_client().get("/health").status_code, 200)

    def test_sheets_health_is_memory_only(self):
        with mock.patch.object(pa, "get_conn") as gc:
            sh.sheets_health()
        gc.assert_not_called()


class TestNotifyRare(unittest.TestCase):
    def setUp(self):
        nt._retry_due["at"] = None
        nt._wake.clear()

    def test_default_loop_period_is_30_min(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("NOTIFY_LOOP_S", None)
            self.assertEqual(ncfg.loop_period_s(), 1800)
        with mock.patch.dict("os.environ", {"NOTIFY_LOOP_S": "3600"}):
            self.assertEqual(ncfg.loop_period_s(), 3600)

    def test_wake_sets_event_immediately(self):
        self.assertFalse(nt._wake.is_set())
        nt.wake_notify_worker()
        self.assertTrue(nt._wake.wait(0.01))

    def test_first_attempt_failure_wakes_loop(self):
        with mock.patch.object(nt.ndb, "enqueue_notify", side_effect=RuntimeError("db")):
            nt._enqueue_and_deliver("DB1", 1, {})
        self.assertTrue(nt._wake.is_set())
        self.assertIsNotNone(nt._retry_due["at"])

    def test_retry_shortens_wait(self):
        with mock.patch.object(nt.ncfg, "digest_enabled", return_value=False):
            self.assertEqual(nt.next_wait_s(), float(ncfg.loop_period_s()))
            nt._note_retry(30)
            self.assertLessEqual(nt.next_wait_s(), 30.5)

    def test_wait_until_digest_hour(self):
        now = datetime(2027, 1, 5, 6, 0, tzinfo=timezone.utc)
        with mock.patch.object(nt.ncfg, "digest_enabled", return_value=True), \
                mock.patch.object(nt.ncfg, "digest_hour", return_value=8), \
                mock.patch.object(nt.ncfg, "digest_tz", return_value=timezone.utc), \
                mock.patch.object(nt.ncfg, "loop_period_s", return_value=36000):
            self.assertAlmostEqual(nt.next_wait_s(now), 2 * 3600 + 5, delta=1)

    def test_digest_before_hour_no_db(self):
        now = datetime(2027, 1, 5, 6, 0, tzinfo=timezone.utc)
        with mock.patch.object(nt.ncfg, "digest_enabled", return_value=True), \
                mock.patch.object(nt, "cfg_db_url", return_value="postgres://x"), \
                mock.patch.object(nt.ncfg, "digest_hour", return_value=8), \
                mock.patch.object(nt.ncfg, "digest_tz", return_value=timezone.utc), \
                mock.patch.object(nt.ndb, "claim_digest") as cd:
            self.assertFalse(nt.maybe_send_digest(now))
        cd.assert_not_called()

    def test_loop_waits_on_event_not_fixed_minute(self):
        waits = []

        def fake_wait(t):
            waits.append(t)
            raise SystemExit
        with mock.patch.object(nt, "process_due_once", return_value=0), \
                mock.patch.object(nt, "maybe_send_digest", return_value=False), \
                mock.patch.object(nt.ncfg, "digest_enabled", return_value=False), \
                mock.patch.object(nt, "_wait", side_effect=fake_wait):
            with self.assertRaises(SystemExit):
                nt._loop()
        self.assertEqual(waits, [float(ncfg.loop_period_s())])


class TestRemindersQuiet(unittest.TestCase):
    def test_interval_is_long(self):
        self.assertGreaterEqual(rem.CHECK_EVERY_S, 1800)

    def test_quiet_hours_skip_all_db(self):
        # 22:00 and 03:00 Kyiv (UTC+2 in winter)
        for utc_h in (20, 1, 6):
            now = datetime(2027, 1, 10, utc_h, 30, tzinfo=timezone.utc)
            with mock.patch.object(rem, "find_reminder_candidates") as f, \
                    mock.patch.object(pa, "get_conn") as gc:
                self.assertEqual(rem.run_reminders_once(now), 0)
            f.assert_not_called(); gc.assert_not_called()

    def test_daytime_queries_db(self):
        now = datetime(2027, 1, 10, 10, 0, tzinfo=timezone.utc)  # 12:00 Kyiv
        with mock.patch.object(rem, "find_reminder_candidates", return_value=[]) as f:
            rem.run_reminders_once(now)
        f.assert_called_once()


class TestSheetsRare(unittest.TestCase):
    def test_sync_interval_is_long(self):
        self.assertGreaterEqual(sh.SYNC_EVERY_S, 1800)


class TestPoolIdleClose(RealPoolBase):
    def setUp(self):
        super().setUp()
        self.p_sched = mock.patch.object(pa, "_schedule_prune"); self.sched = self.p_sched.start()

    def tearDown(self):
        self.p_sched.stop()
        super().tearDown()

    def test_return_schedules_prune(self):
        c = pa.get_conn(); pa.return_conn(c)
        self.sched.assert_called()

    def test_prune_closes_idle_without_queries(self):
        c = pa.get_conn(); pa.return_conn(c)
        rt.C.reset()
        pa._last_used[id(c)] = time.monotonic() - pa.DB_POOL_IDLE_CLOSE_S - 5
        self.assertEqual(pa.prune_idle_connections(), 1)
        self.assertTrue(c.closed)
        self.assertEqual(rt.C.sql, [])
        self.assertEqual(pa.connection_pool._pool, [])

    def test_prune_keeps_recent(self):
        c = pa.get_conn(); pa.return_conn(c)
        self.assertEqual(pa.prune_idle_connections(), 0)
        self.assertFalse(c.closed)

    def test_stale_connection_after_suspend_is_replaced(self):
        c1 = pa.get_conn(); pa.return_conn(c1)
        pa._last_used[id(c1)] = time.monotonic() - pa.DB_POOL_IDLE_CLOSE_S - 5
        rt.C.reset()
        c2 = pa.get_conn()
        self.assertIsNot(c1, c2)
        self.assertTrue(c1.closed)
        self.assertNotIn("SELECT 1", rt.C.sql)   # no ping on a probably dead socket
        pa.return_conn(c2)


if __name__ == "__main__":
    unittest.main()

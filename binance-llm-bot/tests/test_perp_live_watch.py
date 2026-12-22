#!/usr/bin/env python3
"""perp_live_watch 单元测试：心跳陈旧判定、冷却与重启上限。"""
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import perp_live_watch as W  # noqa: E402


class TestDiagnose(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.td.name, 'state.json')
        self.ledger = os.path.join(self.td.name, 'ledger.json')
        self.watch_state = os.path.join(self.td.name, 'watch.json')
        self.log = os.path.join(self.td.name, 'watch.log')
        for p in (self.state, self.ledger):
            with open(p, 'w') as f:
                json.dump({}, f)
        self.orig = (W.STATE, W.LEDGER, W.WATCH_STATE, W.EVENT_LOG)
        W.STATE, W.LEDGER, W.WATCH_STATE, W.EVENT_LOG = self.state, self.ledger, self.watch_state, self.log

    def tearDown(self):
        W.STATE, W.LEDGER, W.WATCH_STATE, W.EVENT_LOG = self.orig
        self.td.cleanup()

    def _age(self, path, minutes):
        t = time.time() - minutes * 60
        os.utime(path, (t, t))

    def test_fresh_ledger_is_healthy(self):
        self._age(self.state, 2)
        self._age(self.ledger, 2)
        with mock.patch.object(W, 'process_pids', return_value=[12345]):
            info = W.diagnose()
        self.assertTrue(info['alive'])
        self.assertFalse(info['dead'])

    def test_stale_ledger_is_dead_even_when_process_alive(self):
        self._age(self.state, 1)
        self._age(self.ledger, 30)
        with mock.patch.object(W, 'process_pids', return_value=[12345]):
            info = W.diagnose()
        self.assertTrue(info['alive'])
        self.assertTrue(info['dead'])
        self.assertIn('未更新', info['reason'])

    def test_missing_process_is_handled_by_launchd(self):
        with mock.patch.object(W, 'process_pids', return_value=[]):
            info = W.diagnose()
        self.assertFalse(info['alive'])
        self.assertFalse(info['dead'])


class TestRestartGuard(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.watch_state = os.path.join(self.td.name, 'watch.json')
        self.log = os.path.join(self.td.name, 'watch.log')
        self.orig = (W.WATCH_STATE, W.EVENT_LOG)
        W.WATCH_STATE, W.EVENT_LOG = self.watch_state, self.log

    def tearDown(self):
        W.WATCH_STATE, W.EVENT_LOG = self.orig
        self.td.cleanup()

    def test_kill_targets_only_given_pids(self):
        with mock.patch.object(W.os, 'getpgid', return_value=99999), \
                mock.patch.object(W.os, 'kill') as kill:
            W.restart_process([4242])
        kill.assert_called_once_with(4242, W.signal.SIGTERM)

    def test_skips_same_process_group(self):
        with mock.patch.object(W.os, 'getpgrp', return_value=7), \
                mock.patch.object(W.os, 'getpgid', return_value=7), \
                mock.patch.object(W.os, 'kill') as kill:
            W.restart_process([4242])
        kill.assert_not_called()

    def test_hourly_restart_cap_counts_recent_only(self):
        now = 1_000_000.0
        st = {'restarts': [now - 7200, now - 100, now - 200]}
        self.assertEqual(len(W.hourly_restarts(st, now)), 2)


if __name__ == '__main__':
    unittest.main()

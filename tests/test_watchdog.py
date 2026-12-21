import datetime as dt
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location('watchdog', scripts / 'watchdog.py')
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class WatchdogTests(unittest.TestCase):
    def test_staleness_and_cooldown(self):
        self.assertFalse(w.should_recover_pages(100000, 99000, 100100, 0))
        self.assertTrue(w.should_recover_pages(100000, 97000, 100100, 0))
        self.assertFalse(w.should_recover_pages(100000, 97000, 100100, 100000))
        self.assertFalse(w.should_recover_pages(101000, 97000, 100100, 0))

    def test_timezones_and_timer(self):
        self.assertEqual(w.generated_at('2026-12-21T15:20:03+08:00'),
                         dt.datetime(2026, 12, 21, 7, 20, 3, tzinfo=dt.timezone.utc).timestamp())
        self.assertIsNone(w.last_trigger('n/a'))
        self.assertEqual(w.last_trigger('Mon 2026-12-21 15:20:00 CST'),
                         w.generated_at('2026-12-21T15:20:00+08:00'))
        with self.assertRaises(ValueError):
            w.generated_at('2026-12-21T15:20:03')

    def test_recovery_confirmation_requires_public_update(self):
        with patch.object(w.time, 'sleep'), patch.object(w, 'public_timestamp', return_value=97000):
            self.assertFalse(w.verify_recovery(100000))
        with patch.object(w.time, 'sleep'), patch.object(w, 'public_timestamp', return_value=100000):
            self.assertTrue(w.verify_recovery(100000))

    def test_recovery_preserves_json_and_pushes_only_snapshot(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            target = root / 'site/data/moon.json'
            target.parent.mkdir(parents=True)
            target.write_text('{"generated_at":"2026-12-21T15:20:03+08:00"}')
            state = root / 'state/last-recovery'
            with patch.object(w, 'run') as cmd, patch.object(w, 'STATE', state):
                before = json.loads(target.read_text())
                w.repair_pages(root, 123456)
                self.assertEqual(json.loads(target.read_text()), before)
                self.assertTrue(target.read_bytes().endswith(b'\n'))
                self.assertEqual(state.read_text(), '123456')
                self.assertTrue(any(call.args[:4] == ('git', 'push', 'origin', 'HEAD:main') for call in cmd.call_args_list))
                w.repair_pages(root, 123457)
                self.assertFalse(target.read_bytes().endswith(b'\n'))

    def test_failed_push_does_not_record_success(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            target = root / 'site/data/moon.json'
            target.parent.mkdir(parents=True)
            target.write_text('{}')
            state = root / 'state/last-recovery'
            def fail_push(*args, **kwargs):
                if args[:2] == ('git', 'push'):
                    raise RuntimeError('failure')
            with patch.object(w, 'run', side_effect=fail_push), patch.object(w, 'STATE', state):
                with self.assertRaises(RuntimeError):
                    w.repair_pages(root, 123456)
            self.assertFalse(state.exists())

    def test_real_git_recovery_pushes_valid_snapshot_to_isolated_remote(self):
        with tempfile.TemporaryDirectory() as t:
            base = Path(t)
            remote, work = base / 'remote.git', base / 'work'
            subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
            subprocess.run(['git', 'init', '-q', str(work)], check=True)
            subprocess.run(['git', '-C', str(work), 'checkout', '-qb', 'main'], check=True)
            for key, value in [('user.name', 'Test'), ('user.email', 'test@example.invalid')]:
                subprocess.run(['git', '-C', str(work), 'config', key, value], check=True)
            target = work / 'site/data/moon.json'
            target.parent.mkdir(parents=True)
            target.write_text('{"generated_at":"2026-12-21T15:20:03+08:00"}')
            for command in (['add', '.'], ['commit', '-qm', 'initial'],
                            ['remote', 'add', 'origin', str(remote)], ['push', '-q', 'origin', 'main']):
                subprocess.run(['git', '-C', str(work)] + command, check=True)
            with patch.object(w, 'STATE', base / 'state/last-recovery'):
                w.repair_pages(work, 123456)
            snapshot = subprocess.check_output(['git', '--git-dir', str(remote), 'show', 'main:site/data/moon.json'])
            self.assertEqual(json.loads(snapshot)['generated_at'], '2026-12-21T15:20:03+08:00')
            self.assertTrue(snapshot.endswith(b'\n'))

if __name__ == '__main__':
    unittest.main()

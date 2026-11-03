"""MotorAI's own long-running MATLAB (motorai_sil_server.m) used when no shared session is reachable.

A Python thread stands in for the MATLAB loop: same queue folder protocol, same result files.
Run with: python -m unittest discover -s tests -p test_sil_server.py
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Optimize.agent_silhelper import sil_session
from Optimize.agent_silhelper.sil_session import (close_shared_model, connect_shared_engine,
                                                   ensure_sil_server, network_options,
                                                   release_orphaned_shared_runs, run_matlab_job)


def contract():
    return {**network_options(), 'schema_version': 1, 'protocol_version': 1,
            'role': 'server', 'connection_id': 'c' * 32,
            'simulink_to_controller_bytes': 264, 'controller_to_simulink_bytes': 200}


class FakeMatlabServer(threading.Thread):
    """Mirror of motorai_sil_server.m: claim the oldest *.request.json, run it, write done_path."""

    def __init__(self, queue: Path, hang_jobs=False):
        super().__init__(daemon=True)
        self.queue, self.hang_jobs, self.handled, self.stop_event = queue, hang_jobs, [], threading.Event()
        self.loaded_models = set()

    def run(self):
        self.queue.mkdir(parents=True, exist_ok=True)
        (self.queue / 'server.json').write_text(json.dumps({'pid': os.getpid()}), encoding='utf-8')
        while not self.stop_event.is_set():
            entries = sorted(self.queue.glob('*.request.json'))
            if not entries:
                time.sleep(0.02)
                continue
            claimed = entries[0].with_name(entries[0].name.replace('.request.json', '.running.json'))
            try:
                entries[0].rename(claimed)
            except OSError:
                continue
            entry = json.loads(claimed.read_text(encoding='utf-8'))
            self.handled.append(entry['kind'])
            status = 'done'
            if entry['kind'] == 'job':
                request = json.loads(Path(entry['request_file']).read_text(encoding='utf-8'))
                if self.hang_jobs:
                    claimed.unlink()
                    continue  # never answers: the caller times out
                self.loaded_models.add(request['model_path'])
                Path(request['result_path']).write_text(json.dumps(
                    {'status': 'done' if request['action'] == 'run' else 'prepared', 'diagnostics': {},
                     'raw_scopes': {}, 'network_config': contract()}), encoding='utf-8')
            elif entry['kind'] == 'close':
                status = 'closed' if entry['model_path'] in self.loaded_models else 'not_loaded'
                self.loaded_models.discard(entry['model_path'])
            elif entry['kind'] == 'exit':
                status = 'exiting'
            Path(entry['done_path']).write_text(json.dumps({'status': status}), encoding='utf-8')
            claimed.unlink()
            if entry['kind'] == 'exit':
                (self.queue / 'server.json').unlink()
                return


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.queue = root / 'server'
        for name, value in (('_server_directory', self.queue), ('_marker_directory', root / 'markers')):
            patcher = patch.object(sil_session, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gmp = root / 'gmp'
        (self.gmp / 'tools/gmp_sil/sil_helper').mkdir(parents=True)
        (self.gmp / 'tools/gmp_sil/sil_helper/gmp_sil_helper.hpp').write_text('', encoding='utf-8')
        self.model = root / 'common/simulink/model.slx'
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b'model')
        self.launches = []

    def start_fake(self, **kwargs):
        server = FakeMatlabServer(self.queue, **kwargs)
        self.addCleanup(server.stop_event.set)
        server.start()
        return server

    def fake_launch(self, **kwargs):
        def launch(directory):
            self.launches.append(directory)
            self.server = self.start_fake(**kwargs)
        return patch.object(sil_session, '_launch_sil_server', side_effect=launch)

    def test_without_matlab_engine_jobs_go_to_one_kept_open_matlab(self):
        with patch.dict(sys.modules, {'matlab': None, 'matlab.engine': None}):
            engine, process = connect_shared_engine()
        self.assertEqual((engine, process), (None, 'server'))
        self.assertIn('matlab.engine', sil_session.engine_fallback_reason())
        with self.fake_launch():
            for action in ('prepare', 'run', 'run'):
                result = run_matlab_job(self.model, action=action, gmp_root=self.gmp, network=network_options())
                self.assertEqual(result['network_config']['connection_id'], 'c' * 32)
        self.assertEqual(len(self.launches), 1)  # started once, reused for every later job
        self.assertEqual(self.server.handled, ['job', 'job', 'job'])
        self.assertEqual(list(self.queue.glob('*.request.json')), [])
        self.assertEqual(list((self.queue.parent / 'markers').glob('*.json')), [])

    def test_last_round_closes_the_model_and_the_matlab(self):
        with self.fake_launch():
            run_matlab_job(self.model, action='run', gmp_root=self.gmp, network=network_options())
            status = close_shared_model(self.model, mode='server')
        self.assertEqual(status, 'closed')
        self.assertEqual(self.server.handled, ['job', 'close', 'exit'])
        self.server.join(2)
        self.assertIsNone(sil_session.sil_server_info())
        self.assertEqual(close_shared_model(self.model, mode='server'), 'no_shared_session')

    def test_batch_mode_never_starts_the_server(self):
        with patch.dict(os.environ, {sil_session.SIL_MATLAB_MODE_ENV: 'batch'}):
            self.assertEqual(connect_shared_engine(), (None, 'batch'))
        with self.fake_launch():
            self.assertEqual(close_shared_model(self.model, mode='batch'), 'no_shared_session')
        self.assertEqual(self.launches, [])

    def test_timeout_aborts_the_simulation(self):
        self.start_fake(hang_jobs=True)
        aborted = []
        with patch.object(sil_session, 'abort_shared_simulation', side_effect=aborted.append), \
             patch.object(sil_session, '_stop_process') as stop, patch.object(time, 'time', side_effect=self._clock()):
            with self.assertRaises(TimeoutError):
                run_matlab_job(self.model, action='run', gmp_root=self.gmp, network=network_options(),
                               timeout_sec=5)
        self.assertEqual(aborted, [network_options()['transmit_port']])
        stop.assert_called_once()  # a job that ignores the abort gets MotorAI's MATLAB restarted

    def test_jobs_queued_by_killed_processes_are_withdrawn(self):
        self.queue.mkdir(parents=True)
        dead = self.queue / '1_dead.request.json'
        alive = self.queue / '2_alive.request.json'
        process = __import__('subprocess').Popen([sys.executable, '-c', 'pass'])
        process.wait()
        dead.write_text(json.dumps({'kind': 'job', 'owner_pid': process.pid}), encoding='utf-8')
        alive.write_text(json.dumps({'kind': 'job', 'owner_pid': os.getpid()}), encoding='utf-8')
        release_orphaned_shared_runs()
        self.assertFalse(dead.exists())
        self.assertTrue(alive.exists())

    @staticmethod
    def _clock():
        start = [1000.0]

        def tick():
            start[0] += 1.0  # each poll advances a second, so the test does not wait in real time
            return start[0]
        return tick


if __name__ == '__main__':
    unittest.main()

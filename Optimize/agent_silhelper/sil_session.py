"""Prepare the model-owned GMP SIL contract before launching a controller."""
from __future__ import annotations

import ipaddress
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any

# Which MATLAB runs the SIL jobs:
# - "auto" (default): a shared MATLAB session when one is reachable (matlab.engine.shareEngine in MATLAB and
#   MATLAB Engine for Python in this Python), otherwise MotorAI's own long-running MATLAB ("server").
# - "shared": require a shared session.
# - "server": MotorAI starts one MATLAB (motorai_sil_server.m) the first time a job needs it and sends every
#   later job to it through a queue folder; no MATLAB Engine for Python is needed. It stays open, with the
#   project model loaded, until MotorAI closes it after the last round.
# - "batch": a separate "matlab -batch" process per job (cold start and model load every time).
SIL_MATLAB_MODE_ENV = 'MOTORAI_SIL_MATLAB'
SIL_MATLAB_MODES = ('auto', 'shared', 'server', 'batch')


def network_options(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or {}
    address = str(data.get('target_address') or '127.0.0.1').strip()
    if address.lower() == 'localhost':
        address = '127.0.0.1'
    ipaddress.IPv4Address(address)
    transport = str(data.get('transport') or 'udp').lower()
    if transport not in ('udp', 'tcp'):
        raise ValueError('SIL transport must be udp or tcp')
    result = {'transport': transport, 'target_address': address}
    for key, default in [('receive_port', 12500), ('transmit_port', 12501)]:
        value = int(data.get(key, default))
        if not 1 <= value <= 65535:
            raise ValueError(f'{key} must be in [1, 65535]')
        result[key] = value
    if transport == 'udp' and result['receive_port'] == result['transmit_port']:
        raise ValueError('UDP controller and model must use different ports')
    return result


def validate_contract(data: dict[str, Any]) -> dict[str, Any]:
    if data.get('schema_version') != 1 or data.get('role') != 'server':
        raise ValueError('Expected a GMP SIL schema_version=1 server contract')
    if data.get('protocol_version') != 1:
        raise ValueError('Expected GMP SIL protocol_version=1')
    if not re.fullmatch(r'[0-9a-fA-F]{32}', str(data.get('connection_id', ''))):
        raise ValueError('Missing or invalid model-generated connection_id; prepare the model first')
    network_options(data)
    # MotorAI's xplt.config.h selects the packed dp_sil buffers.
    for key, expected in [('simulink_to_controller_bytes', 264), ('controller_to_simulink_bytes', 200)]:
        if data.get(key) != expected:
            raise ValueError(f'{key} must be {expected} for the MotorAI dp_sil ABI')
    return dict(data)


def write_contract(path: Path, contract: dict[str, Any]) -> None:
    validate_contract(contract)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def matlab_executable() -> str:
    configured = os.environ.get('GMP_MATLAB_EXECUTABLE', '').strip()
    if configured:
        if not Path(configured).is_file():
            raise FileNotFoundError(f'GMP_MATLAB_EXECUTABLE does not exist: {configured}')
        return configured
    available = shutil.which('matlab')
    if available:
        return available
    if os.name == 'nt':
        directory = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'MATLAB'
        releases = sorted(p for p in directory.glob('R20[0-9][0-9][ab]')
                          if 'R2022b' <= p.name <= 'R2025b' and (p/'bin/matlab.exe').is_file())
        if releases:
            return str(releases[-1]/'bin/matlab.exe')
    raise FileNotFoundError('MATLAB was not found; set GMP_MATLAB_EXECUTABLE to a supported MATLAB executable')


def resolve_gmp_root(root: str | Path | None = None) -> Path:
    value = root or os.environ.get('GMP_PRO_LOCATION')
    if not value:
        settings = Path(__file__).resolve().parents[2] / 'motorai_settings.json'
        if settings.is_file():
            value = json.loads(settings.read_text(encoding='utf-8-sig')).get('paths', {}).get('gmp_root')
    if not value:
        raise ValueError('GMP root is required for SIL preparation')
    result = Path(value).expanduser().resolve()
    if not (result/'tools/gmp_sil/sil_helper/gmp_sil_helper.hpp').is_file():
        raise ValueError(f'Configured platform does not provide the new GMP SIL protocol: {result}')
    return result


def sil_matlab_mode(value: str | None = None) -> str:
    mode = str(value or os.environ.get(SIL_MATLAB_MODE_ENV) or 'auto').strip().lower()
    if mode not in SIL_MATLAB_MODES:
        raise ValueError(f'{SIL_MATLAB_MODE_ENV} must be one of {", ".join(SIL_MATLAB_MODES)}, got {mode!r}')
    return mode


_engine_fallback_reason = ''


def engine_fallback_reason() -> str:
    """Why the last connect_shared_engine() call did not return a shared session."""
    return _engine_fallback_reason


def connect_shared_engine(session_name: str | None = None, mode: str | None = None):
    """Return (engine, session name) for a shared MATLAB session, or (None, 'server' / 'batch')."""
    global _engine_fallback_reason
    mode = sil_matlab_mode(mode)
    if mode in ('batch', 'server') and not session_name:
        _engine_fallback_reason = f'{SIL_MATLAB_MODE_ENV}={mode}'
        return None, mode
    try:
        import matlab.engine
    except Exception as exc:  # not installed, or not built for this Python version
        if mode == 'shared' or session_name:
            raise RuntimeError(f'MATLAB Engine for Python cannot be imported in {sys.executable}: {exc}') from exc
        _engine_fallback_reason = f'Python {sys.version.split()[0]} 无法导入 matlab.engine（{exc}）'
        return None, 'server'
    sessions = list(matlab.engine.find_matlab())
    if session_name:
        if session_name not in sessions:
            raise RuntimeError(f"Requested MATLAB session '{session_name}' not found. Available: {sessions}")
        target = session_name
    elif sessions:
        target = sessions[0]
    elif mode == 'shared':
        raise RuntimeError('No shared MATLAB session found. In MATLAB run: matlab.engine.shareEngine')
    else:
        _engine_fallback_reason = '没有已共享的 MATLAB 会话（MATLAB 中未执行 matlab.engine.shareEngine）'
        return None, 'server'
    _engine_fallback_reason = ''
    return matlab.engine.connect_matlab(target), target


class FileLock:
    """Exclusive lock on a file across processes; the OS releases it if the holder dies."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._handle = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    @staticmethod
    def _try_lock(handle) -> bool:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def acquire(self, on_wait=None, poll_sec: float = 1.0) -> None:
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, 'a+b')
        announced = False
        while not self._try_lock(handle):
            if not announced and on_wait is not None:
                on_wait()
                announced = True
            time.sleep(poll_sec)
        self._handle = handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()


# A run in a shared session cannot be stopped by killing its process tree: MATLAB is not a child of the
# caller. Each shared run therefore leaves a marker naming its owner process and the model's local SIL
# port. Over UDP the model would otherwise keep waiting for a killed controller up to GMP's
# established-link timeout (2000 s); one datagram shorter than a GMP SIL header makes the model's
# GMP_SIL_Core fail the exchange at once, so the simulation ends and the session is free again.
# (Over TCP the killed controller's connection reset already ends the simulation.)
def _marker_directory() -> Path:
    return Path(tempfile.gettempdir()) / 'motorai_shared_sil'


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def abort_shared_simulation(port: int, address: str = '127.0.0.1') -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        for _ in range(3):
            sender.sendto(b'\0', (address, int(port)))


def release_orphaned_shared_runs() -> list[str]:
    """Abort shared-session simulations whose owning process has gone; return their models."""
    directory = _marker_directory()
    released = []
    for marker in sorted(directory.glob('*.json')) if directory.is_dir() else []:
        data = None
        try:
            data = json.loads(marker.read_text(encoding='utf-8'))
            if _process_alive(int(data.get('pid', 0))):
                continue
            if data.get('transport') == 'udp':
                abort_shared_simulation(int(data['simulink_port']))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        marker.unlink(missing_ok=True)
        released.append(str(data.get('model', marker.stem)) if isinstance(data, dict) else marker.stem)
    # Jobs a killed process queued for MotorAI's MATLAB but that have not started yet.
    queue = _server_directory()
    for entry in sorted(queue.glob('*.request.json')) if queue.is_dir() else []:
        try:
            owner = int(json.loads(entry.read_text(encoding='utf-8')).get('owner_pid', 0))
        except (OSError, ValueError, TypeError):
            continue
        if owner and not _process_alive(owner):
            entry.unlink(missing_ok=True)
    return released


# ---- MotorAI's own long-running MATLAB (motorai_sil_server.m) ---------------------------------------
def _server_directory() -> Path:
    return Path(tempfile.gettempdir()) / 'motorai_sil_server'


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, path)


def sil_server_info() -> dict[str, Any] | None:
    """The running MotorAI MATLAB ({'pid', 'release', ...}), or None."""
    try:
        info = json.loads((_server_directory() / 'server.json').read_text(encoding='utf-8-sig'))
        return info if _process_alive(int(info.get('pid', 0))) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _launch_sil_server(directory: Path) -> None:
    helper = Path(__file__).resolve().parent
    quote = lambda path: str(path).replace("'", "''")
    expression = f"addpath('{quote(helper)}'); motorai_sil_server('{quote(directory)}'); exit;"
    options: dict[str, Any] = {'cwd': str(helper), 'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL,
                               'stderr': subprocess.DEVNULL, 'close_fds': True}
    if os.name == 'nt':
        # The launcher hands over to MATLAB.exe and exits, so stopping a MotorAI task (taskkill /T of its
        # process tree) leaves this MATLAB running; its simulations are aborted separately.
        options['creationflags'] = (getattr(subprocess, 'DETACHED_PROCESS', 0)
                                    | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    else:
        options['start_new_session'] = True
    subprocess.Popen([matlab_executable(), '-nosplash', '-r', expression], **options)


def ensure_sil_server(timeout_sec: int = 600, on_start=None) -> dict[str, Any]:
    """Return the running MotorAI MATLAB, starting it once if needed (one per computer)."""
    info = sil_server_info()
    if info is not None:
        return info
    directory = _server_directory()
    directory.mkdir(parents=True, exist_ok=True)
    lock = FileLock(directory / 'start.lock')
    lock.acquire(poll_sec=0.5)
    try:
        info = sil_server_info()
        if info is not None:
            return info
        (directory / 'server.json').unlink(missing_ok=True)
        for stale in directory.glob('*.running.json'):
            stale.unlink(missing_ok=True)
        if on_start is not None:
            on_start()
        _launch_sil_server(directory)
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            info = sil_server_info()
            if info is not None:
                return info
            time.sleep(0.5)
        raise TimeoutError(f'MotorAI MATLAB did not start within {timeout_sec} seconds ({matlab_executable()})')
    finally:
        lock.release()


def _stop_process(pid: int) -> None:
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _server_request(entry: dict[str, Any], done_path: Path, timeout_sec: int, info: dict[str, Any],
                    on_timeout=None) -> str:
    """Queue one entry for MotorAI's MATLAB and wait for its status."""
    queue = _server_directory()
    name = f'{time.time_ns():020d}_{os.getpid()}_{uuid.uuid4().hex[:8]}.request.json'
    request = queue / name
    pid = int(info['pid'])
    _write_json_atomic(request, {**entry, 'done_path': str(done_path), 'owner_pid': os.getpid()})
    try:
        deadline = time.time() + timeout_sec
        while not done_path.is_file():
            if not _process_alive(pid):
                raise RuntimeError('MotorAI 的常驻 MATLAB 已退出（被关闭或崩溃），本次任务未完成；'
                                   '下一次仿真会重新启动它。')
            if time.time() > deadline:
                if on_timeout is not None:
                    on_timeout()
                grace = time.time() + 30
                while not done_path.is_file() and time.time() < grace and _process_alive(pid):
                    time.sleep(0.2)
                if not done_path.is_file():
                    _stop_process(pid)  # stuck: MotorAI owns this MATLAB, the next job starts a new one
                raise TimeoutError(f'MotorAI MATLAB did not finish {entry.get("kind")} within {timeout_sec} seconds')
            time.sleep(0.2)
    finally:
        request.unlink(missing_ok=True)  # withdraw it if MATLAB has not picked it up
    return str(json.loads(done_path.read_text(encoding='utf-8-sig')).get('status', ''))


def stop_sil_server(timeout_sec: int = 60) -> str:
    """Ask MotorAI's MATLAB to exit unless other work is queued; returns what happened."""
    info = sil_server_info()
    if info is None:
        return 'not_running'
    queue = _server_directory()
    if any(queue.glob('*.request.json')) or any(queue.glob('*.running.json')):
        return 'busy'
    done = queue / f'exit_{uuid.uuid4().hex[:8]}.done.json'
    try:
        return _server_request({'kind': 'exit'}, done, timeout_sec, info)
    finally:
        done.unlink(missing_ok=True)


def _register_shared_run(model: Path, network: dict[str, Any]) -> Path:
    directory = _marker_directory()
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / f'{os.getpid()}_{uuid.uuid4().hex[:8]}.json'
    marker.write_text(json.dumps({'pid': os.getpid(), 'model': str(model), 'transport': network['transport'],
                                  'simulink_port': network['transmit_port'], 'started': time.time()}),
                      encoding='utf-8')
    return marker


def _engine_timeout_errors() -> tuple[type[BaseException], ...]:
    engine_module = sys.modules.get('matlab.engine')
    engine_timeout = getattr(engine_module, 'TimeoutError', None)
    return (TimeoutError, engine_timeout) if isinstance(engine_timeout, type) else (TimeoutError,)


def _wait_shared_job(future, timeout_sec: int, action: str, network: dict[str, Any]) -> None:
    timeouts = _engine_timeout_errors()
    try:
        future.result(timeout=timeout_sec)
        return
    except timeouts:
        pass
    if action == 'run' and network.get('transport') == 'udp':
        abort_shared_simulation(network['transmit_port'])
    try:
        future.result(timeout=30)
    except timeouts:
        future.cancel()
    except Exception:
        pass
    raise TimeoutError(f'MATLAB SIL {action} timed out after {timeout_sec} seconds (shared MATLAB session)')


def close_shared_model(model_path: str | Path, *, mode: str | None = None, timeout_sec: int = 60) -> str:
    """Close a model kept open in the shared MATLAB session; returns what happened.

    'closed', 'not_loaded', 'busy', 'unsaved_changes' (left open), 'other_file', 'timeout', or
    'no_shared_session' when jobs run in separate MATLAB processes (nothing is kept open then).
    """
    engine, process = connect_shared_engine(mode=mode)
    if engine is None:
        info = sil_server_info() if process == 'server' else None
        if info is None:
            return 'no_shared_session'
        release_orphaned_shared_runs()
        queue = _server_directory()
        done = queue / f'close_{uuid.uuid4().hex[:8]}.done.json'
        try:
            status = _server_request({'kind': 'close', 'model_path': str(Path(model_path).expanduser().resolve())},
                                     done, timeout_sec, info)
        finally:
            done.unlink(missing_ok=True)
        # MotorAI started that MATLAB only for these simulations; let it go with the model.
        if status in ('closed', 'not_loaded'):
            stop_sil_server(timeout_sec)
        return status
    release_orphaned_shared_runs()
    engine.addpath(str(Path(__file__).resolve().parent), nargout=0)
    future = engine.motorai_sil_close(str(Path(model_path).expanduser().resolve()), nargout=1, background=True)
    try:
        return str(future.result(timeout=timeout_sec))
    except _engine_timeout_errors():
        future.cancel()
        return 'timeout'


def run_matlab_job(model_path: str | Path, *, action: str = 'prepare',
                   gmp_root: str | Path | None = None, network: dict[str, Any] | None = None,
                   scope_vars: list[str] | None = None, timeout_sec: int = 1800,
                   expected_connection_id: str | None = None, engine=None,
                   open_model_ui: bool = False, process_started=None,
                   matlab_process: str | None = None) -> dict[str, Any]:
    """Run one SIL job in `engine` (a shared session), MotorAI's MATLAB ("server") or a "batch" MATLAB.

    Without an engine, matlab_process defaults to "batch" when MOTORAI_SIL_MATLAB=batch, else "server".
    """
    model = Path(model_path).expanduser().resolve()
    if not model.is_file() or model.suffix.lower() != '.slx':
        raise FileNotFoundError(f'Simulink model does not exist: {model}')
    if action not in ('prepare', 'run'):
        raise ValueError(f'Unsupported SIL action: {action}')
    root = resolve_gmp_root(gmp_root)
    if network is None:
        path = model.parent/'network.json'
        network = json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}
    helper_directory = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix='motorai_sil_') as temporary:
        directory = Path(temporary)
        request = {'model_path': str(model), 'action': action, 'gmp_root': str(root),
                   'network': network_options(network), 'scope_vars': scope_vars or [],
                   'result_path': str(directory/'result.json'),
                   'expected_connection_id': expected_connection_id or ''}
        request['open_model_ui'] = bool(open_model_ui and (engine is not None or os.name == 'nt'))
        request_path = directory/'request.json'
        request_path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
        quote = lambda path: str(path).replace("'", "''")
        expression = f"addpath('{quote(helper_directory)}'); motorai_sil_job('{quote(request_path)}');"
        process_kind = matlab_process or ('batch' if sil_matlab_mode() == 'batch' else 'server')
        if engine is None and process_kind == 'server':
            release_orphaned_shared_runs()
            info = ensure_sil_server(on_start=lambda: print(
                '[stage] 正在启动 MotorAI 常驻 MATLAB（仅首次需要约 1 分钟，之后保持打开直到全部轮次完成）。',
                flush=True))
            marker = _register_shared_run(model, request['network']) if action == 'run' else None
            udp_port = request['network']['transmit_port'] if request['network']['transport'] == 'udp' else None
            try:
                status = _server_request(
                    {'kind': 'job', 'request_file': str(request_path)}, directory / 'done.json', timeout_sec,
                    info, on_timeout=(lambda: abort_shared_simulation(udp_port))
                    if action == 'run' and udp_port else None)
            finally:
                if marker is not None:
                    marker.unlink(missing_ok=True)
            console, returncode = f'[MotorAI MATLAB pid {info["pid"]}] {status}', 0
        elif engine is None:
            command = [matlab_executable(), '-batch', expression]
            if os.name == 'nt':
                command.insert(1, '-wait')
            creationflags = 0 if request['open_model_ui'] else getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            process = subprocess.Popen(command, cwd=model.parent, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='utf-8', errors='replace', creationflags=creationflags)
            if process_started is not None:
                process_started(process)
            try:
                stdout, stderr = process.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                # MATLAB's Windows executable launches a child process; stop the entire job.
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                else:
                    process.kill()
                process.communicate()
                raise TimeoutError(f'MATLAB SIL {action} timed out after {timeout_sec} seconds')
            console = stdout + stderr
            returncode = process.returncode
        else:
            # Free the session first: MATLAB queues this job behind any simulation still running.
            release_orphaned_shared_runs()
            output = io.StringIO()
            marker = _register_shared_run(model, request['network']) if action == 'run' else None
            try:
                engine.addpath(str(helper_directory), nargout=0)
                future = engine.motorai_sil_job(str(request_path), nargout=0, stdout=output, stderr=output,
                                                background=True)
                _wait_shared_job(future, timeout_sec, action, request['network'])
            finally:
                if marker is not None:
                    marker.unlink(missing_ok=True)
            console, returncode = output.getvalue(), 0
        if not (directory/'result.json').is_file():
            raise RuntimeError(f'MATLAB SIL {action} did not produce a result (exit {returncode}):\n{console[-12000:]}')
        result = json.loads((directory/'result.json').read_text(encoding='utf-8-sig'))
        result.setdefault('diagnostics', {})['matlab_console'] = console[-20000:]
        if returncode or result.get('status') == 'failed':
            raise RuntimeError(result.get('diagnostics', {}).get('error_msg') or console[-12000:])
        validate_contract(result['network_config'])
        return result

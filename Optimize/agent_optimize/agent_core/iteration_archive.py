"""Immutable iteration evidence, copied from the existing candidate workspace.

Execution paths (including generated batch scripts) deliberately stay unchanged.
Only archives use round/candidate/iteration_XXX/log; no batch scripts are copied.
"""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import sys

from .checkpoint import write_result_json


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def iteration_dirs(root: Path) -> list[Path]:
    return sorted(p for p in root.glob('iteration_*')
                  if p.is_dir() and p.name.removeprefix('iteration_').isdigit())


def update_summary(root: Path, **fields) -> dict:
    summary = read_json(root / 'candidate_summary.json')
    records = [read_json(p / 'iteration.json') for p in iteration_dirs(root)]
    scored = [r for r in records if r.get('status') == 'completed'
              and isinstance(r.get('overall_score'), (int, float))
              and math.isfinite(r['overall_score'])]
    best = max(scored, key=lambda r: r['overall_score']) if scored else {}
    summary.update(schema_version=1, candidate_id=root.name,
                   iterations_recorded=len(records),
                   evaluations_completed=sum(r.get('status') == 'completed' for r in records),
                   iterations_failed=sum(r.get('status') in ('failed', 'interrupted') for r in records),
                   best_iteration_id=best.get('iteration_id'),
                   best_score=best.get('overall_score'), updated_at=timestamp())
    summary.update(fields)
    write_result_json(root / 'candidate_summary.json', summary)
    return summary


def recover_interrupted_iterations(ctx, workspace_log: Path) -> None:
    """After a killed process, copy its last partial outputs before a retry overwrites them."""
    root = Path(ctx.automation()['iteration_archive_root'])
    for folder in iteration_dirs(root):
        record = read_json(folder / 'iteration.json')
        if record.get('status') != 'running':
            continue
        archive = IterationArchive.__new__(IterationArchive)
        archive.ctx, archive.root, archive.folder = ctx, root, folder
        archive.workspace_log, archive.log = workspace_log, folder / 'log'
        archive.copied = {}
        archive.before = {Path(p): tuple(state) for p, state in
                          read_json(archive.log / 'workspace_state.json').items()}
        archive.copy_outputs()
        for name in ('iteration_stdout.txt', 'iteration_stderr.txt'):
            source = ctx.project_config_dir / name
            if source.is_file():
                shutil.copy2(source, archive.log / name)
        record.update(status='interrupted', finished_at=timestamp())
        write_result_json(folder / 'iteration.json', record)
    update_summary(root)


def archive_root(ctx, history_path: Path, header_path: Path) -> Path:
    configured = ctx.automation().get('iteration_archive_root')
    if configured:
        return ctx.resolve_config_path(str(configured))
    # Standalone optimizer jobs also keep the same per-candidate layout.
    return header_path.parent.parent if header_path.parent.name == 'src' else history_path.parent


class IterationArchive:
    def __init__(self, ctx, history_path: Path, header_path: Path):
        self.ctx = ctx
        self.root = archive_root(ctx, history_path, header_path)
        self.workspace_log = history_path.parent
        self.copied = {}
        indexes = [int(p.name.removeprefix('iteration_')) for p in iteration_dirs(self.root)]
        index = max(indexes, default=0) + 1
        self.folder = self.root / f'iteration_{index:03d}'
        self.log = self.folder / 'log'
        self.before = self._file_states()
        self.log.mkdir(parents=True, exist_ok=False)
        write_result_json(self.log / 'workspace_state.json',
                          {str(p): state for p, state in self.before.items()})
        self.record = dict(schema_version=1, iteration_id=self.folder.name,
                           turn=ctx.automation().get('_archive_turn'),
                           status='running', started_at=timestamp())
        write_result_json(self.folder / 'iteration.json', self.record)
        if header_path.is_file():
            shutil.copy2(header_path, self.folder / 'paras.generated.h')
            from .parameters.parameter_header_editor import ParameterHeaderError, read_tunable_parameters
            try:
                write_result_json(self.folder / 'parameters.json', read_tunable_parameters(header_path))
            except ParameterHeaderError:
                pass  # The tool reports invalid headers, and the original header is retained.
        self._copy_input('evaluation_config', 'evaluation_config.json')
        self._copy_input('scope_map', 'simulation/scope_channel_map.json')
        if ctx.project_config_path.is_file():
            shutil.copy2(ctx.project_config_path, self.log / 'agent_project.json')
        job = ctx.automation().get('_archive_job_file')
        if job and Path(job).is_file():
            shutil.copy2(job, self.log / 'candidate.json')
        ctx._active_iteration_archive = self
        update_summary(self.root, status='running')

    def _copy_input(self, key: str, default: str):
        source = self.ctx.resolve_config_path(str(self.ctx.automation().get(key, default)))
        if source.is_file():
            target = self.log / default
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    def _files(self):
        # Scripts and aggregate histories do not belong to a single evaluation.
        excluded = {'optimization_history.jsonl', 'tuning_result.json',
                    'candidate_summary.json', 'candidate_evidence.json', 'run_optimize_stdout.txt',
                    'run_optimize_stderr.txt'}
        for parent, dirs, files in os.walk(self.workspace_log):
            dirs[:] = [d for d in dirs if d != 'iterations' and not d.startswith('iteration_')]
            for name in files:
                path = Path(parent) / name
                if (name not in excluded and not name.startswith('.') and not path.is_symlink()
                        and path.suffix.lower() not in {'.bat', '.cmd', '.exe', '.dll', '.pdb', '.obj', '.tmp'}):
                    yield path

    def _file_states(self):
        paths = set(self._files())
        paths.update(p for p in self._output_paths() if p.is_file())
        return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in paths}

    def _output_paths(self):
        paths = {}
        for key, relative in (('build_agent_log', 'build/build.log'),
                              ('run_exe_log', 'build/run_exe.log'),
                              ('simulation_result', 'simulation/processed.json'),
                              ('evaluation_result', 'evaluation_result.json'),
                              ('evaluation_summary', 'evaluation_summary.txt')):
            raw = self.ctx.automation().get(key)
            if not raw:
                continue
            path = self.ctx.resolve_config_path(str(raw))
            paths[path] = self.log / relative
            if key == 'simulation_result':
                paths[path.with_name('raw.json')] = self.log / 'simulation/raw.json'
        return paths

    def copy_outputs(self):
        states = self._file_states()
        routes = {p: self.log / p.relative_to(self.workspace_log)
                  for p in states if p.is_relative_to(self.workspace_log)}
        routes.update(self._output_paths())
        for path, target in routes.items():
            state = states.get(path)
            if state is None or self.before.get(path) == state or self.copied.get(path) == state:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            self.copied[path] = state

    def evaluated(self, parameters: dict, evaluation: dict, history_path: Path) -> str | None:
        self.copy_outputs()
        write_result_json(self.folder / 'parameters.json', parameters)
        self.record['overall_score'] = evaluation.get('overall_score')
        # Keep the evaluation together with its wave even when output paths are customized.
        write_result_json(self.log / 'evaluation_result.json', evaluation)
        path = self.log / 'simulation/processed.json'
        return os.path.relpath(path, history_path.parent).replace('\\', '/') if path.is_file() else None

    def finish(self, context: dict, error: str | None = None):
        self.copy_outputs()
        parameters = context.get('current_parameters_before_run')
        if parameters is not None:
            write_result_json(self.folder / 'parameters.json', parameters)
        self.record.update(status='completed' if context.get('status') == 'ok' and not error else 'failed',
                           stage=context.get('stage'), finished_at=timestamp(),
                           parameters_rolled_back=context.get('parameters_rolled_back', False))
        if error:
            self.record['error'] = error
        elif context.get('error'):
            self.record['error'] = context['error']
        write_result_json(self.log / 'tuning_context.json', context)
        write_result_json(self.folder / 'iteration.json', self.record)
        update_summary(self.root)


class _Tee:
    def __init__(self, original, stream):
        self.original, self.stream = original, stream

    def write(self, text):
        self.original.write(text)
        self.stream.write(text)
        self.stream.flush()
        return len(text)

    def flush(self):
        self.original.flush()
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.original, name)


@contextmanager
def capture_turn(ctx, turn: int, messages: list):
    """Preserve model/tool dialogue and console output without changing execution paths."""
    ctx.automation()['_archive_turn'] = turn
    ctx._active_iteration_archive = None
    start = max(0, len(messages) - 1)  # Include the user prompt that started this turn.
    ctx._turn_archives = []
    log = ctx.project_config_dir
    log.mkdir(parents=True, exist_ok=True)
    with (log / 'iteration_stdout.txt').open('w', encoding='utf-8') as out, \
            (log / 'iteration_stderr.txt').open('w', encoding='utf-8') as err:
        try:
            with redirect_stdout(_Tee(sys.stdout, out)), redirect_stderr(_Tee(sys.stderr, err)):
                yield
        finally:
            out.flush()
            err.flush()
            for archive in ctx._turn_archives:
                write_result_json(archive.log / 'agent_turn.json', {'turn': turn, 'messages': messages[start:]})
                shutil.copy2(log / 'iteration_stdout.txt', archive.log / 'iteration_stdout.txt')
                shutil.copy2(log / 'iteration_stderr.txt', archive.log / 'iteration_stderr.txt')
    ctx.automation().pop('_archive_turn', None)


def save_candidate_result(ctx, result: dict) -> None:
    root = Path(ctx.automation()['iteration_archive_root'])
    summary = update_summary(root, status=result.get('status'),
                             iterations_completed=result.get('iterations_completed', 0),
                             iterations_requested=result.get('iterations_requested'),
                             final_evaluation=result.get('final_evaluation', {}))
    archived = dict(result)
    files = dict(result.get('result_files', {}))
    best = summary.get('best_iteration_id')
    if best:
        log = root / best / 'log'
        for key, relative in (('evaluation_config', 'evaluation_config.json'),
                              ('evaluation_result', 'evaluation_result.json'),
                              ('evaluation_summary', 'evaluation_summary.txt'),
                              ('simulation_result', 'simulation/processed.json')):
            files[key] = str(log / relative)
    files['optimization_history'] = str(root / 'optimization_history.jsonl')
    archived['result_files'] = files
    write_result_json(root / 'tuning_result.json', archived)

"""Round archives are evidence copies; candidates/ remains the execution workspace."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from Optimize.agent_optimize.agent_core.checkpoint import write_result_json
from Optimize.agent_optimize.agent_core.iteration_archive import (
    iteration_dirs, read_json, recover_interrupted_iterations, timestamp, update_summary,
)
from Optimize.agent_optimize.agent_core.config import ProjectContext
from Competition.f280049c_project import copy_f280049c_project


def copy_evidence_tree(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('*.bat', '*.BAT', '*.cmd', '*.CMD', '__pycache__'))


def _history_records(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    result = []
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        try:
            record = json.loads(line)
            if isinstance(record, dict):
                result.append(record)
        except ValueError:
            continue
    return result


def archive_candidate(candidate: Path, target: Path, *, status: str | None = None,
                      include_optimization: bool = True, migrate_legacy: bool = False,
                      gmp_root: Path | None = None) -> None:
    """Archive generation, summaries and sources without copying the cumulative log tree."""
    target.mkdir(parents=True, exist_ok=True)
    copy_evidence_tree(candidate / 'log/generate', target / 'generation')
    # Keep generated source separately from the final best-parameter source.
    if not (target / 'generation/src').exists():
        copy_evidence_tree(candidate / 'src', target / 'generation/src')
    copy_evidence_tree(candidate / 'src', target / 'src')
    job = read_json(candidate / 'candidate.json')
    if job:
        write_result_json(target / 'candidate.json', job)
    if (candidate / 'project/f280049c/.project').is_file():
        gmp = job.get('gmp_path') or gmp_root
        copy_f280049c_project(target, template=candidate, gmp_root=Path(gmp) if gmp else None)

    if not include_optimization:
        update_summary(target, status=status or 'ready')
        return

    log = candidate / 'log/optimize'
    records = _history_records(log / 'optimization_history.jsonl')
    # Upgrade previous-version waveform-only snapshots when continuing an old workspace.
    # Missing old logs cannot be recovered, so these entries explicitly say partial.
    if migrate_legacy and not iteration_dirs(target):
        snapshots = sorted((log / 'simulation/iterations').glob('*_processed.json'))
        if not snapshots and (log / 'simulation/processed.json').is_file():
            snapshots = [log / 'simulation/processed.json']
        for index, source in enumerate(snapshots, 1):
            folder = target / f'iteration_{index:03d}'
            sim = folder / 'log/simulation'
            sim.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, sim / 'processed.json')
            record = next((r for r in records if r.get('processed_snapshot')
                           and Path(r['processed_snapshot']).name == source.name), {})
            evaluation = record.get('evaluation_result', {})
            if not record and source.name == 'processed.json':
                evaluation = (read_json(log / 'tuning_result.json').get('final_evaluation')
                              or read_json(log / 'evaluation_result.json'))
            write_result_json(folder / 'iteration.json', dict(
                iteration_id=folder.name, status='completed', legacy_partial=True,
                overall_score=evaluation.get('overall_score'), imported_at=timestamp()))
            if evaluation:
                write_result_json(folder / 'log/evaluation_result.json', evaluation)
            parameters = record.get('parameters_evaluated') or record.get('parameters_before')
            if parameters:
                write_result_json(folder / 'parameters.json', parameters)
            for old in records:
                if old is record:
                    old['processed_snapshot'] = f'{folder.name}/log/simulation/processed.json'

    # History references must resolve relative to the archive, not the execution workspace.
    for record in records:
        snapshot = record.get('processed_snapshot')
        if snapshot and not str(snapshot).startswith('iteration_'):
            source = Path(snapshot)
            if not source.is_absolute():
                source = (log / source).resolve()
            record['processed_snapshot'] = os.path.relpath(source, target).replace('\\', '/')
    if records:
        (target / 'optimization_history.jsonl').write_text(
            ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records), encoding='utf-8')

    for name in ('run_optimize_stdout.txt', 'run_optimize_stderr.txt', 'candidate_evidence.json'):
        source = log / name
        if source.is_file():
            shutil.copy2(source, target / name)
    tuning = read_json(log / 'tuning_result.json')
    fields = {}
    if not tuning:
        evaluation = read_json(log / 'evaluation_result.json')
        if evaluation:
            fields['final_evaluation'] = evaluation
    if tuning:
        fields.update(status=tuning.get('status'), iterations_completed=tuning.get('iterations_completed', 0),
                      final_evaluation=tuning.get('final_evaluation', {}))
    if status:
        fields['status'] = status
    summary = update_summary(target, **fields)
    if tuning:
        best = summary.get('best_iteration_id')
        files = tuning.setdefault('result_files', {})
        files['optimization_history'] = str(target / 'optimization_history.jsonl')
        if best:
            for key, relative in (('evaluation_config', 'evaluation_config.json'),
                                  ('evaluation_result', 'evaluation_result.json'),
                                  ('evaluation_summary', 'evaluation_summary.txt'),
                                  ('simulation_result', 'simulation/processed.json')):
                files[key] = str(target / best / 'log' / relative)
        write_result_json(target / 'tuning_result.json', tuning)


def finalize_candidate(candidate: Path, *, status: str | None = None) -> None:
    target = read_json(candidate / 'candidate.json').get('_archive_candidate_dir')
    if target:
        root = Path(target)
        log = candidate / 'log/optimize'
        config_path = log / 'agent_project.json'
        config = read_json(config_path)
        config.setdefault('automation', {})['iteration_archive_root'] = str(root)
        ctx = ProjectContext(log, config_path, log, config)
        recover_interrupted_iterations(ctx, log)
        archive_candidate(candidate, root, status=status)

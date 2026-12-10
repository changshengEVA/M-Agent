"""Offline wheel build, clean-environment installation, and installed CLI smoke test."""
from __future__ import annotations

import hashlib
import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='artifacts/installation')
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    wheels = ROOT / 'artifacts' / 'wheels'
    environment = ROOT / '.venv-v0'
    commands = []

    def run(args, name, cwd=ROOT):
        completed = subprocess.run([str(arg) for arg in args], cwd=cwd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', errors='replace')
        (output / (name + '.stdout.txt')).write_text(completed.stdout, encoding='utf-8')
        (output / (name + '.stderr.txt')).write_text(completed.stderr, encoding='utf-8')
        commands.append({'command': [str(arg) for arg in args], 'cwd': str(cwd),
                         'exit_code': completed.returncode, 'stdout': name + '.stdout.txt',
                         'stderr': name + '.stderr.txt'})
        if completed.returncode:
            raise RuntimeError(f'{name} failed ({completed.returncode}): {completed.stderr}')
        return completed.stdout

    result = {'passed': False, 'commands': commands}
    try:
        run([sys.executable, '-m', 'pip', 'wheel', '--no-cache-dir', '--no-index', '--no-deps',
             '--no-build-isolation', '--wheel-dir', wheels, ROOT], 'build')
        candidates = tuple(wheels.glob('m_agent-*.whl'))
        if len(candidates) != 1:
            raise RuntimeError('Expected exactly one versioned wheel; select a clean artifacts/wheels directory')
        wheel = candidates[0]
        run([sys.executable, '-m', 'venv', environment], 'venv')
        python = environment / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
        run([python, '-m', 'pip', 'install', '--no-cache-dir', '--no-index', '--no-deps',
             '--force-reinstall', wheel], 'install')
        run([python, '-m', 'pip', 'check'], 'pip-check')
        location = run([python, '-I', '-c', 'import m_agent; print(m_agent.__file__)'], 'import', output).strip()
        if not Path(location).resolve().is_relative_to(environment.resolve()):
            raise RuntimeError('Import escaped the installed environment')
        registry = json.loads(run([python, '-I', '-m', 'm_agent'], 'capabilities', output))
        if len(registry) != 4:
            raise RuntimeError('Installed built-in registry is incomplete')
        demo = json.loads(run([python, '-I', '-m', 'm_agent', 'demo'], 'demo', output))
        if demo['stop']['phase'] != 'stopped' or not any(a['status'] == 'resolved' for a in demo['affair_judgments']):
            raise RuntimeError('Installed demonstration did not complete')
        if len(demo['operation_evidence']) != 1 or not demo['operation_evidence'][0]['payload']['effects']['playback_completed']:
            raise RuntimeError('Installed demonstration lacks actual simulated completion evidence')
        run([python, '-I', '-m', 'm_agent.web.server', '--help'], 'real-web-help', output)
        assets = json.loads(run([python, '-I', '-c',
            'import json; from importlib.resources import files; import m_agent.real_runtime; '
            'print(json.dumps({name:len(files("m_agent.web").joinpath("static",name).read_bytes()) '
            'for name in ("index.html","app.js","style.css","recorder-worklet.js",'
            '"monitor.html","monitor.js","monitor.css")}))'], 'installed-real-assets', output))
        if not all(assets.values()):
            raise RuntimeError('Installed frontend is incomplete')
        result.update(passed=True, wheel=str(wheel.relative_to(ROOT)),
                      wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                      installed_import=location, demo_counts=demo['counts'], real_frontend_assets=assets,
                      external_model='not_run', external_audio_device='not_run')
    except Exception as exc:
        result['error'] = str(exc)
    (output / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(('PASS' if result['passed'] else 'FAIL') + ': offline build, installation and installed CLI')
    print(output / 'results.json')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

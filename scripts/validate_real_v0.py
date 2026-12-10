"""Explicit, billable real service acceptance. Not part of offline unittest discovery."""
import argparse
import asyncio
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from m_agent.real_scenario import run_scenario

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default='artifacts/real-validation/scenario')
    args = parser.parse_args()
    result = asyncio.run(run_scenario(args.output))
    print('PASS' if result['passed'] else 'FAIL', len(result['checks']), 'checks', result['elapsed_s'], 'seconds')
    sys.exit(0 if result['passed'] else 1)

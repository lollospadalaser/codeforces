"""Self-healing backfill driver.

Completes the exact k-tables for the user's graded virtual contests, then
rewrites the exact virtual-history outputs, then completes the date-probe
contests (1749/2130/2200) and validates them. Resilient to network blips:
every fetch round retries after a short sleep until tables are complete.

Run:  .venv/bin/python run_backfill.py          (safe to re-run / interrupt)
Log:  appends to out/backfill_run.log
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cflib import api, internals  # noqa: E402

LOG = os.path.join(HERE, 'out', 'backfill_run.log')
USER_CONTESTS = [2247, 2250, 2248, 2244, 2241, 2236]
PROBE_CONTESTS = [1749, 2130, 2200]


def say(msg):
    line = f"[driver {time.strftime('%F %T')}] {msg}"
    print(line, flush=True)
    with open(LOG, 'a') as fh:
        fh.write(line + '\n')


def fetch_until_complete(ids, label, max_rounds=300, pause=90):
    """Rounds of fetch_fields; retries on network aborts; True when all done."""
    for rnd in range(1, max_rounds + 1):
        contests = []
        for cid in ids:
            rc = api.rating_changes(cid)
            if rc is None:
                say(f'{label}: rating data for {cid} unavailable; retrying')
                break
            contests.append((cid, rc))
        else:
            stats = internals.fetch_fields(contests, log=print, logfile=LOG)
            missing = [cid for cid, c in stats['per_contest'].items() if not c['complete']]
            say(f"{label} round {rnd}: fetched {stats['fetched']} "
                f"(aborted={stats['aborted']}); incomplete: {missing}")
            if not missing:
                return True
        time.sleep(pause)
    return False


def run(cmd, label):
    p = subprocess.run([sys.executable] + cmd, cwd=HERE,
                       capture_output=True, text=True)
    with open(LOG, 'a') as fh:
        fh.write(p.stdout + p.stderr)
    say(f'{label} exit={p.returncode}')
    return p.returncode


def main():
    say('=== driver start ===')
    ok = fetch_until_complete(USER_CONTESTS, 'stageA(user contests)')
    say(f'stage A complete={ok}')
    if ok:
        run(['virtual_history.py', '--since', '2024-01-01',
             '--exact', '--exact-limit', '0'], 'stageB(virtual_history --exact)')
    ok2 = fetch_until_complete(PROBE_CONTESTS, 'stageC(date probes)')
    say(f'stage C complete={ok2}')
    for cid in PROBE_CONTESTS:
        run(['exact_check.py', '--contest', str(cid)], f'exact_check {cid}')
    say('=== ALL DONE ===')


if __name__ == '__main__':
    main()

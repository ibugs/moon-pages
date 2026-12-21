"""Check the MOON export timer and recover a stale Pages deployment."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request

from push_window import in_push_window

ROOT = Path.home() / 'project/moon-pages'
STATE = Path.home() / '.local/state/moon-pages-watchdog/last-recovery'
PUBLIC_URL = 'https://moon.rendong.info/data/moon.json'
BEIJING = dt.timezone(dt.timedelta(hours=8))


def run(*args, cwd=None, timeout=90, check=True):
    return subprocess.run(args, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def generated_at(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError('snapshot timestamp lacks timezone')
    return parsed.timestamp()


def public_timestamp():
    # GitHub Pages supports byte ranges; read only the timestamp at the start.
    req = urllib.request.Request(PUBLIC_URL + '?watchdog=' + str(int(time.time())),
                                 headers={'Range': 'bytes=0-1023', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=35) as response:
        data = response.read(1024)
    match = re.match(rb'\s*\{\s*"schema_version"\s*:\s*1\s*,\s*"generated_at"\s*:\s*"([^"]+)"', data)
    if not match:
        raise ValueError('public snapshot has an unexpected header')
    return generated_at(match.group(1).decode('ascii'))


def timer_properties():
    cmd = run('systemctl', '--user', 'show', 'moon-pages-export.timer',
              '-p', 'ActiveState', '-p', 'UnitFileState', '-p', 'LastTriggerUSec')
    return dict(line.split('=', 1) for line in cmd.stdout.splitlines() if '=' in line)


def last_trigger(value):
    if not value or value == 'n/a':
        return None
    # This server and the existing timer use Asia/Shanghai.
    return dt.datetime.strptime(value[:23], '%a %Y-%m-%d %H:%M:%S').replace(tzinfo=BEIJING).timestamp()


def should_recover_pages(remote, public, now, last_recovery):
    return (remote <= now + 300 and public <= now + 300 and
            remote - public >= 1800 and now - last_recovery >= 21600)


def read_last_recovery():
    try:
        return float(STATE.read_text().strip())
    except FileNotFoundError:
        return 0.0


def repair_pages(repo, now):
    # Alternate trailing whitespace so every recovery has an actual site/** change.
    snapshot = repo / 'site/data/moon.json'
    content = snapshot.read_bytes()
    json.loads(content)
    snapshot.write_bytes(content[:-1] if content.endswith(b'\n') else content + b'\n')
    run('git', 'config', 'user.name', 'MOON Pages Watchdog', cwd=repo)
    run('git', 'config', 'user.email', 'moon-pages-watchdog@users.noreply.github.com', cwd=repo)
    run('git', 'add', '--', 'site/data/moon.json', cwd=repo)
    run('git', 'commit', '-m', 'Retry stale MOON Pages deployment', '--', 'site/data/moon.json', cwd=repo)
    run('git', 'push', 'origin', 'HEAD:main', cwd=repo, timeout=120)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(str(now))
    print('RECOVERY: pushed a fresh Pages deployment; outcome requires later verification', flush=True)


def verify_recovery(remote):
    for _ in range(4):
        time.sleep(30)
        try:
            if remote - public_timestamp() < 1800:
                print('OK: recovered public snapshot verified', flush=True)
                return True
        except (OSError, ValueError):
            pass
    print('ALERT: public recovery not verified; next check will retry after cooldown', flush=True)
    return False


def main():
    now = time.time()
    unresolved = False
    props = timer_properties()
    if props.get('ActiveState') != 'active' or props.get('UnitFileState') != 'enabled':
        run('systemctl', '--user', 'enable', '--now', 'moon-pages-export.timer')
        print('RECOVERY: enabled and started export timer', flush=True)
        props = timer_properties()
    local = generated_at(json.loads((ROOT / 'site/data/moon.json').read_text())['generated_at'])
    trigger = last_trigger(props.get('LastTriggerUSec'))
    result = run('systemctl', '--user', 'show', 'moon-pages-export.service', '-p', 'Result', '--value').stdout.strip()
    if result not in ('success', '') or (trigger is not None and trigger - local >= 900):
        print('ALERT: export service failed or local export is older than the latest timer trigger', flush=True)
        if in_push_window(dt.datetime.now(BEIJING)):
            previous_local = local
            run('systemctl', '--user', 'start', 'moon-pages-export.service', timeout=270)
            local = generated_at(json.loads((ROOT / 'site/data/moon.json').read_text())['generated_at'])
            print('RECOVERY: retried export; generated_at=' + dt.datetime.fromtimestamp(local, BEIJING).isoformat(), flush=True)
            if local <= previous_local:
                print('ALERT: export retry did not produce a newer snapshot', flush=True)
                unresolved = True
        else:
            print('INFO: export retry deferred until the publishing window', flush=True)
            unresolved = True
    public = public_timestamp()
    with tempfile.TemporaryDirectory(prefix='moon-watchdog-') as temp:
        repo = Path(temp) / 'repo'
        run('git', 'clone', '--quiet', '--depth=1', 'git@github.com:ibugs/moon-pages.git', str(repo), timeout=120)
        remote = generated_at(json.loads((repo / 'site/data/moon.json').read_text())['generated_at'])
        print('CHECK: local=%s remote=%s public=%s lag_seconds=%.0f' % (
            dt.datetime.fromtimestamp(local, BEIJING).isoformat(),
            dt.datetime.fromtimestamp(remote, BEIJING).isoformat(),
            dt.datetime.fromtimestamp(public, BEIJING).isoformat(), remote - public), flush=True)
        if should_recover_pages(remote, public, now, read_last_recovery()):
            repair_pages(repo, now)
            unresolved |= not verify_recovery(remote)
        elif remote - public >= 1800:
            print('ALERT: stale Pages detected; recovery suppressed by cooldown or invalid future timestamp', flush=True)
            unresolved = True
        else:
            print('OK: public snapshot is current relative to repository', flush=True)
    if unresolved:
        raise RuntimeError('publishing remains unresolved')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Do not print command output or environment values, which could contain credentials.
        print('ERROR: watchdog check failed (' + type(exc).__name__ + ')', flush=True)
        raise SystemExit(1)

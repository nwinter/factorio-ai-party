#!/usr/bin/env python3
"""(mt309, note-mt309-g) Before a run: does every harness in its roster start under the current player scope?

  harness_smoke.py ROSTER [--tree DIR]

For each roster row, a throwaway folder in a scratch launch tree (tools/mt/launch-tree.sh from HEAD, default
worktrees/pog-smoke) and one short headless start of the real CLI as the launcher starts it:
  grok, agy, muse,  under tools/agent-scope.py (the exact process scope a player gets: POG_ISOLATED runs) with the
                    provider traffic through a netgate.py port holding that CLI's allowlist (full_tools.NETGATE_ALLOW);
                    Grok with its run-local home (tools/grok-home.py) and $grok_env, agy through tools/agy-local.py,
                    Muse with the scope's native config and home (and `muse skills list --source user` must be empty),
  codex             Codex with the POG Codex home and its own sandbox off, as launch-agent.sh's isolated player (refused
                    while personal Codex reads 99% or more or is stale: never on credits)
  claude            the launcher's own claude_settings (sandbox and Read rules, run with the run env's POG_ISOLATED and
                    POG_READ_SCOPE) and $claude_unset $claude_vars $claude_flags (tools/profile-flags.sh)
Each is asked for the single word OK (one small model call: a Grok row lands on Grok's window, so check Grok rows
only while no Grok run is going; a run's window change is its arm's burn, note-mt309-e). A row passes when the CLI exits 0, prints OK, and no "Operation not permitted"
or "failed to start" shows. Prints one JSON line per row and exits 1 if any failed. One small model call per row.
The throwaway folders are removed; the scratch tree stays for the next check.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
WORKTREES = Path.home()/'code/personal/player-of-games/worktrees'
sys.path.insert(0, str(ROOT/'tools'))
from full_tools import NETGATE_ALLOW
PROMPT = 'Reply with the single word OK.'
# The run environment the launcher sees (tools/mt/launch.py's isolated sprints, as in runs/*/op/full-env.json)
RUN_ENV = dict(POG_ISOLATED='1', POG_READ_SCOPE='1', POG_BROKER='1', POG_CONTINUOUS='1')


def roster(path):
    rows = []
    for line in Path(path).read_text().splitlines():
        if line.startswith('#') or not line.strip():
            continue
        team, name, kind, route, model, effort = line.split('\t')[:6]
        rows.append(dict(team=team, name=name, kind=kind, route=route, model=model, effort=effort))
    return rows


def codex_window_ok():
    """(ok, percent): the personal Codex window below 99% and fresh (codex_scope_smoke.live_ok), so a smoke call is
    never on credits."""
    from codex_scope_smoke import live_ok
    return live_ok()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


LEARN = False      # main --learn: every row's gate passes every host and logs it (netgate.py --learn)


def gate(kind, folder):
    port = free_port()
    if LEARN or kind not in NETGATE_ALLOW:
        args = ['--learn', str(port), str(folder/'netgate.jsonl')]
    else:
        cfg = folder/'netgate.json'
        cfg.write_text(json.dumps({'agents': {'smoke': {'port': port, 'allow': NETGATE_ALLOW[kind], 'kind': kind}}}))
        args = [str(cfg), str(folder/'netgate.jsonl')]
    p = subprocess.Popen([sys.executable, str(ROOT/'tools/mt/netgate.py'), *args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(('127.0.0.1', port), 0.2).close(); return p, f'http://127.0.0.1:{port}'
        except OSError:
            time.sleep(0.1)
    p.kill(); raise RuntimeError('netgate did not listen')


def proxy_lines(proxy):
    return (f'export HTTPS_PROXY={proxy} HTTP_PROXY={proxy} ALL_PROXY={proxy} https_proxy={proxy} http_proxy={proxy} '
            f'all_proxy={proxy} NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1')


def scoped(tree, row, folder):
    kind, m, e = row['kind'], row['model'], row['effort']
    gp, proxy = gate(kind, folder)
    try:
        lines = ['#!/usr/bin/env bash', f"cd '{folder}'", proxy_lines(proxy), f"source '{tree}/tools/profile-flags.sh'"]
        if kind == 'grok':
            env = dict(os.environ, **RUN_ENV)     # POG_ISOLATED: a run-local sessions/ (the owner's is denied)
            home_env = subprocess.run([sys.executable, str(tree/'tools/grok-home.py'), 'setup', str(folder), '900'],
                                      capture_output=True, text=True, check=True, env=env).stdout.strip()
            ctx_env = subprocess.run([sys.executable, str(tree/'tools/context.py'), 'setup', 'grok', m, str(folder)],
                                     capture_output=True, text=True, check=True, env=env).stdout.strip()
            lines.append(f"exec env $grok_env {home_env} {ctx_env} \"$grok_bin\" -m {m} --effort {e} -p '{PROMPT}'")
        elif kind == 'agy':
            lines.append(f"exec python3 '{tree}/tools/agy-local.py' -p '{PROMPT}' --model {m} "
                         "--dangerously-skip-permissions --print-timeout 120s")
        elif kind == 'muse':
            lines += ['echo "== user skills"; muse skills list --source user --json',
                      f"echo '== reply'; exec env $muse_env muse exec -c 'hooks={{}}' -c context.foreign_personal_rules=false "
                      f"-c context.foreign_personal_skills=false --model {m} --effort {e} --approval-mode never '{PROMPT}'"]
        elif kind == 'codex':
            # (note-mt309-m) as tools/launch-agent.sh's isolated Codex player: the POG Codex home (agent-scope keys it on
            # ".codex" in the script name; ~/.codex stays denied), Codex's own sandbox off, the run's gate as proxy
            codex_bin = os.environ.get('POG_CODEX_BIN') or '/opt/homebrew/bin/codex'   # (cp29a) as launch-agent.sh
            lines.append(f"exec '{codex_bin}' exec -C '{folder}' -m {m} -c 'model_reasoning_effort=\"{e}\"' "
                         f"-s danger-full-access --skip-git-repo-check '{PROMPT}' < /dev/null")   # exec waits for a piped stdin to close
        script = folder/f'.{kind}-smoke.sh'          # agent-scope keys Muse's native setup on ".muse" in the name
        script.write_text('\n'.join(lines)+'\n'); script.chmod(0o755)
        r = subprocess.run([sys.executable, str(tree/'tools/agent-scope.py'), str(tree), proxy, str(script)], cwd=folder,
                           capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        extra = {}
        if kind == 'muse':
            skills = out.split('== user skills', 1)[-1].split('== reply', 1)[0]
            try:
                extra['user_skills'] = len(json.loads(skills)['skills'])
            except (ValueError, KeyError):
                extra['user_skills'] = 'unreadable'
        return r.returncode, out, extra
    finally:
        gp.terminate()


def gate_hosts(folder):
    """(note-mt309-x) The hosts a row's gate saw: {host: passed}."""
    out = {}
    log = folder/'netgate.jsonl'
    for line in (log.read_text().splitlines() if log.exists() else []):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get('host'):
            out[r['host']] = out.get(r['host'], True) and bool(r.get('passed'))
    return out


def claude(tree, row, folder):
    assert not set('`$\'"\\') & set(PROMPT), 'the prompt goes through eval: no shell syntax'
    route = row['route'] if row['route'] != '-' else 'claude'
    croot = subprocess.run(['/Users/owner/.local/bin/ai-session', 'routes'], capture_output=True, text=True).stdout
    croot = next((l.split()[-1] for l in croot.splitlines() if l.split()[:2] == [route, 'claude']), None)
    if not croot:
        return 1, f'unknown Claude route {route}', {}
    cenv = '-u CLAUDE_CONFIG_DIR' if route == 'claude' else f"CLAUDE_CONFIG_DIR='{croot}'"
    launcher = tree/'tools/launch-agent.sh'
    gp, proxy = gate('claude', folder)
    lines = ['#!/usr/bin/env bash', 'set -u', f"root='{tree}'; dir='{folder}'; run=smoke",
             *(f'export {k}={v}' for k, v in RUN_ENV.items()),
             'source "$root/tools/profile-flags.sh"',
             # the launcher's own Read allowlist and settings writer, taken from the file the run uses
             "eval \"$(sed -n '/^allow=/,/^# Compaction/p' \"$root/tools/launch-agent.sh\" | sed '$d')\"",
             # to the comment after it: its heredoc's JSON has a closing brace at the start of a line
             "eval \"$(sed -n '/^claude_settings() {/,/^# Open a Herdr pane/p' \"$root/tools/launch-agent.sh\" | sed '$d')\"",
             'claude_settings', 'cd "$dir"',
             # (note-mt309-x) the run's gate as Claude Code's proxy, as launch-agent.sh's proxy_env gives it
             proxy_lines(proxy),
             f"eval \"exec env $claude_unset {cenv} $claude_vars /Users/owner/.local/bin/claude --model {row['model']} "
             f"--effort {row['effort']} $claude_flags -p '{PROMPT}' < /dev/null\""]
    assert launcher.exists()
    script = folder/'.claude-smoke.sh'
    script.write_text('\n'.join(lines)+'\n'); script.chmod(0o755)
    try:
        r = subprocess.run(['/bin/bash', str(script)], cwd=folder, capture_output=True, text=True, timeout=300,
                           env={k: v for k, v in os.environ.items() if not k.startswith('CLAUDE_CODE') and k != 'CLAUDECODE'})
    finally:
        gp.terminate()
    f = folder/'.claude/settings.json'
    settings = json.loads(f.read_text()) if f.exists() else {}
    hosts = gate_hosts(folder)
    return r.returncode, r.stdout + r.stderr, dict(sandbox=bool(settings.get('sandbox', {}).get('enabled')), hosts=hosts,
                                                   refused=sorted(h for h, ok in hosts.items() if not ok))


def verdict(rc, out, extra):
    replied = any(l.strip().strip('.').upper() == 'OK' for l in out.splitlines())
    # the scope's own deny of ~/.agents (Nick's skills: never a player's) shows in Codex's log and is the point
    blocked = [l.strip()[:200] for l in out.splitlines() if ('Operation not permitted' in l or 'failed to start' in l)
               and '/.agents/skills' not in l]
    ok = (rc == 0 and replied and not blocked and extra.get('user_skills', 0) == 0 and extra.get('sandbox', True)
          and not extra.get('refused'))
    return ok, replied, blocked


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('roster'); ap.add_argument('--tree', default=str(WORKTREES/'pog-smoke'))
    ap.add_argument('--learn', action='store_true', help="every row's gate passes all hosts and reports them (to find a CLI's)")
    a = ap.parse_args()
    global LEARN
    LEARN = a.learn
    tree = Path(subprocess.run([str(ROOT/'tools/mt/launch-tree.sh'), a.tree], capture_output=True, text=True,
                               check=True).stdout.strip().splitlines()[-1])
    head = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True).stdout.strip()
    failed = 0
    for row in roster(a.roster):
        folder = tree/'runs/smoke'/f"{row['name']}-{int(time.time())}"
        folder.mkdir(parents=True)
        t0 = time.time()
        try:
            if row['kind'] == 'codex' and not codex_window_ok()[0]:
                rc, out, extra = 1, f'personal Codex reads {codex_window_ok()[1]}% of its week or is stale: no call on credits', {}
            elif row['kind'] in ('grok', 'agy', 'muse', 'codex'):
                rc, out, extra = scoped(tree, row, folder)
            elif row['kind'] == 'claude':
                rc, out, extra = claude(tree, row, folder)
            else:
                rc, out, extra = 1, f"no smoke for kind {row['kind']} yet", {}
        except Exception as e:  # a smoke that cannot run is a failed check
            rc, out, extra = 1, repr(e), {}
        ok, replied, blocked = verdict(rc, out, extra)
        failed += not ok
        print(json.dumps(dict(name=row['name'], kind=row['kind'], model=row['model'], ok=ok, exit=rc, replied=replied,
                              blocked=blocked, took_s=round(time.time()-t0, 1), head=head, **extra,
                              tail=None if ok else out[-600:])), flush=True)
        native = folder/'.native-root'
        if native.exists():
            shutil.rmtree(native.read_text().strip(), ignore_errors=True)
        shutil.rmtree(folder, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()

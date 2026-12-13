#!/usr/bin/env bash
# Start an agent on a world: tools/launch-agent.sh RUN_ID WORLD PLAYER MINUTES KIND [MODEL] [EFFORT]
#   KIND: codex | claude | grok | agy | muse
#   Env: POG_ROUTE (ai-session route for codex/claude), POG_TAB (Herdr tab to join), POG_TIME_MODE, POG_NO_WAIT=1
#   (return without clearing trust prompts; the caller runs tools/clear-prompts.sh), and the co-op
#   overrides read by tools/new-run.sh (POG_WS, POG_CLIENT, POG_PLAYER_INDEX, POG_TEAMMATE, ...).
# Creates the workspace, starts the agent in Herdr, and clears first-run trust prompts (we created the folder).
# Prints: PANE TAB WORKSPACE
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# A later shift (tools/start-team.sh, POG_RESUME): one neutral sentence on the prompt, no advice.
resume_sentence='This is a later shift of the same world: your bot and the factory are as the last shift left them. The world stays paused at the start until every agent has launched (a few minutes), then resumes by itself. Read the new deadline.txt; notes.md is where you left off, with a full read needed only if no recovery brief arrived.'
[ "${POG_WORLD_RUNNING:-0}" != 1 ] || resume_sentence='This is a later shift of the same world, which kept running during the handoff. Keep your chosen identity. Read the new deadline.txt and your own notes.md, check current status and coordinate with your teammate before continuing.'
if [ "${POG_CONTINUOUS:-0}" = 1 ]; then
  resume_sentence='Continue in the same world from your own notes.md. Keep your chosen identity, check current status and coordinate with your teammate.'
fi
if [ "${1:-}" = --resume-sentence ]; then echo "$resume_sentence"; exit 0; fi
. "$root/tools/profile-flags.sh"
# agy's loop (.agy-loop.sh) for workspace $dir, model $model, fresh-start limit $limit and prompt file $prompt.
# Continuous play has no game deadline; the operator owns process handoffs.
agy_continuous_script() {
  local agy_web="" agy_client=agy
  [ "${POG_ISOLATED:-0}" != 1 ] || agy_client="python3 '$root/tools/agy-local.py'"
  [ -z "${POG_WEB_BLOCK:-}" ] || agy_web="--settings '$(python3 "$root/tools/full_tools.py" agy-web-off)' $(python3 "$root/tools/full_tools.py" agy-agent "$dir")"
  cat > "$dir/.agy-loop.sh" <<EOL
#!/usr/bin/env bash
cd '$dir'
${proxy_env:+export $proxy_env}
exec > >(tee .agy-last.txt) 2>&1
started=0
woke=""
while :; do
  tokens=\$(\${POG_AGY_TOKENS_CMD:-python3 '$root/tools/context.py' agy-tokens} '$dir')
  memory=\$(python3 '$root/tools/agy_rules.py' digest-rules '$dir' 2>/dev/null)
  if [ "\$started" = 0 ] || { [ "$limit" -gt 0 ] && [ "\$tokens" -ge "$limit" ]; }; then
    args=(-p "\$(cat '$prompt') \$woke

\$memory")
  else
    args=(-c -p "Continue your current work toward the goal. Keep your identity and notes.md current. \$woke

\$memory")
  fi
  touch .agy-stamp
  t0=\$(date +%s)
  '$sleepcap_run' $agy_client "\${args[@]}" --model $model --dangerously-skip-permissions $agy_web --print-timeout ${POG_AGY_TURN_S:-300}s
  ${POG_ONE_TURN:+exit 0}
  # A rolling quota retry horizon is process housekeeping, not a run end.
  q=\$(python3 '$root/tools/agy-quota.py' '$dir' .agy-stamp "\$((\$(date +%s) + 86400))")
  case "\$q" in
    stop) exit 0 ;;
    "") started=1; [ "\$((\$(date +%s) - t0))" -ge 15 ] || sleep "\${POG_AGY_RETRY_WAIT:-30}" ;;
    *) sleep "\$q" ;;
  esac
  woke=""
  case "\$q" in ""|stop) ;; *) woke=\$(python3 '$root/tools/agy-quota.py' --woke '$dir') ;; esac
done
EOL
  chmod +x "$dir/.agy-loop.sh"
}

agy_loop_script() {
  if [ "${POG_CONTINUOUS:-0}" = 1 ]; then agy_continuous_script; return; fi
  # POG_WEB_BLOCK: no web tools for agy (a workspace agent's tool list, and session settings: tools/full_tools.py)
  local agy_web=""
  local agy_client=agy
  [ "${POG_ISOLATED:-0}" != 1 ] || agy_client="python3 '$root/tools/agy-local.py'"
  [ -z "${POG_WEB_BLOCK:-}" ] || agy_web="--settings '$(python3 "$root/tools/full_tools.py" agy-web-off)' $(python3 "$root/tools/full_tools.py" agy-agent "$dir")"
  cat > "$dir/.agy-loop.sh" <<EOL
#!/usr/bin/env bash
cd '$dir'
${proxy_env:+export $proxy_env}
# deadline.txt has minutes only; without explicit seconds date -j takes the current ones (shake2: a turn at 22:46:12).
d=\$(cat deadline.txt)
deadline=\$(date -j -f "%Y-%m-%d %H:%M:%S %Z" "\${d% *}:00 \${d##* }" +%s)
# One agy run. On a quota error (shake5: 277 relaunches 2.5 s apart on the same 429) tools/agy-quota.py logs it to
# context.log and the loop sleeps until the reset, or stops when that is past the deadline. Any other run shorter
# than 15 s waits 30 s before the next. started stays 0 until a run gets past the quota, so the first prompt is sent
# again rather than "Continue" to a conversation that never began.
started=0
# The agy line's --print-timeout ends a turn after turn_s (POG_AGY_TURN_S when the loop is written, default 300), so
# the context check below runs every few minutes: one turn lasted up to an hour and agy compacted itself at
# 276-290K (docs/studies/2026-10-13-agent-minds.md Q3.1: 45% of all main-thread tokens). A turn that ran into the
# timeout is continued with one short line, no re-reads.
turn_s=${POG_AGY_TURN_S:-300}
timed_out=0
turn() {
  d=\$(cat deadline.txt)
  deadline=\$(date -j -f "%Y-%m-%d %H:%M:%S %Z" "\${d% *}:00 \${d##* }" +%s)
  touch .agy-stamp
  t0=\$(date +%s)
  # The wait cap goes on agy only: this loop's own sleep until a quota reset stays a plain sleep.
  '$sleepcap_run' $agy_client "\$@" --model $model --dangerously-skip-permissions $agy_web --print-timeout ${POG_AGY_TURN_S:-300}s
  # ran into the timeout: it ends at turn_s (a turn that ends by itself much later was not cut)
  took=\$((\$(date +%s) - t0)); timed_out=0
  [ "\$took" -ge "\$((turn_s - 2))" ] && [ "\$took" -le "\$((turn_s + 30))" ] && timed_out=1
  q=\$(python3 '$root/tools/agy-quota.py' '$dir' .agy-stamp "\$deadline")
  case "\$q" in
    stop) exit 0 ;;
    "") started=1; [ "\$((\$(date +%s) - t0))" -ge 15 ] || sleep "\${POG_AGY_RETRY_WAIT:-30}" ;;
    *) sleep "\$q" ;;
  esac
  # after a sleep the next turn starts with how long it rested and that the game went on (operator 17:17); the rest
  # is over (resting.json -> resting-last.json)
  case "\$q" in ""|stop) ;; *) woke=\$(python3 '$root/tools/agy-quota.py' --woke '$dir') ;; esac
}
woke=""
# What agy prints is kept (.agy-last.txt, the loop's output from here on), and each turn's prompt ends with notes.md and
# how the last turn ended (d15 trajectory analysis: every turn of Gemini's began with no memory of the one before;
# tools/agy_rules.py digest reads the file's end).
exec > >(tee .agy-last.txt) 2>&1
mem() { python3 '$root/tools/agy_rules.py' digest '$dir' 2>/dev/null; }
# (d20 batch50 E2) a fresh conversation also gets the team's ground rules (fh's .ground_rules.json), as at the shift start
memr() { python3 '$root/tools/agy_rules.py' digest-rules '$dir' 2>/dev/null; }
turn -p "\$(cat '$prompt')

\$(mem)"
${POG_ONE_TURN:+exit 0  # POG_ONE_TURN: smoke tests run the first turn only}
while [ "\$(date +%s)" -lt "\$((deadline - 20))" ]; do
  # (POG_AGY_TOKENS_CMD: tools/test_quota.py's stand-in for the context size)
  tokens=\$(\${POG_AGY_TOKENS_CMD:-python3 '$root/tools/context.py' agy-tokens} '$dir')
  left=\$(( (deadline - \$(date +%s) + 59) / 60 ))
  pre="\${woke:+\$woke }"; woke=""
  # No fresh start in the last 2 minutes: it costs a re-read of notes.md (shake3: Grok's compaction 39 s before its
  # deadline ended its play).
  if [ "\$started" = 0 ]; then
    turn -p "\$(cat '$prompt') \${pre}The deadline is \$left minutes away.

\$(mem)"
  elif [ "$limit" -gt 0 ] && [ "\$tokens" -ge "$limit" ] && [ "\$((deadline - \$(date +%s)))" -gt 120 ]; then
    echo "{\"time\": \"\$(date '+%Y-%m-%d %H:%M:%S')\", \"event\": \"agy-fresh\", \"tokens\": \$tokens}" >> context.log
    turn -p "\$(cat '$prompt') \${pre}This is a fresh conversation: your previous one closed at \$tokens tokens. Recovery is in the brief below; if none arrived, notes.md is the fallback. Read deadline.txt, then check ./fh call status and chat. The deadline is \$left minutes away.

\$(memr)"
  elif [ -n "\$pre" ]; then
    turn -c -p "\${pre}The deadline is \$left minutes away (deadline.txt; the clock: line shows it), the only stop condition.

\$(mem)"
  elif [ "\$timed_out" = 1 ]; then
    turn -c -p "Continue where you were: the harness paused this turn to check your context size; nothing else changed. The deadline is \$left minutes away.

\$(mem)"
  else
    turn -c -p "Continue: the deadline in deadline.txt is \$left minutes away (the clock: line shows it), the only stop condition. Recovery is in the brief below; if none arrived, notes.md is the fallback. Check ./fh call status, ./fh call chat and ./fh board, and keep playing until the deadline has passed.

\$(mem)"
  fi
done
EOL
  chmod +x "$dir/.agy-loop.sh"
}
# tools/test_quota.py writes the loop on its own: --agy-loop DIR MODEL LIMIT PROMPT
if [ "${1:-}" = --agy-loop ]; then dir=$2 model=$3 limit=$4 prompt=$5; agy_loop_script; exit 0; fi
run=$1 world=$2 player=$3 minutes=$4 kind=$5
dir=$("$root/tools/new-run.sh" "$run" "$world" "$player" "$minutes")
# describe.json, one action per line, ready before the agent starts (in shake1 Grok Build's permissions blocked the
# redirect that made it, and grep on the one-line file returned all of it).
"$dir/fh" call describe --format json 2>/dev/null | python3 "$root/tools/describe-lines.py" > "$dir/describe.json" 2>/dev/null \
  || rm -f "$dir/describe.json"
# Harness-specific notes (agent/harness-KIND.md) go before the compaction instructions at the end of AGENTS.md.
python3 "$root/tools/brief.py" harness "$dir" "$kind"
# POG_FULL_TOOLS=1: tools/, team-tools/, gamedata/ and the "Your tools" paragraph (tools/full_tools.py); each harness's
# own settings follow in its case below.
full=${POG_FULL_TOOLS:-0}
[ "$full" = 1 ] && python3 "$root/tools/full_tools.py" workspace "$dir" "$kind"
# agy reads only the first 24000 bytes of AGENTS.md (d15 trajectory analysis: Gemini never saw the action reference);
# the core (tools/brief.py) stays under 20 KB, and tools/agy_rules.py rules warns on stderr if it ever grows past 24000.
[ "$kind" = agy ] && python3 "$root/tools/agy_rules.py" rules "$dir" >/dev/null
prompt="$root/runs/$run/prompt.md"
if [ "${POG_CONTINUOUS:-0}" = 1 ]; then
  printf '%s\n' 'Read AGENTS.md for your instructions, interface and rules. Play Factorio toward the goal and keep notes.md current.' > "$prompt"
  if [ -n "${POG_RESUME:-}" ]; then printf '%s\n' "$resume_sentence" >> "$prompt"; fi
elif [ ! -f "$prompt" ]; then
  cat > "$prompt" <<'EOP'
Read AGENTS.md in this directory; it has your instructions, interface, rules, and deadline. Then play Factorio until the deadline in deadline.txt, keeping notes.md current, and finish with the final summary it asks for.
EOP
  if [ -n "${POG_RESUME:-}" ]; then printf '%s\n' "$resume_sentence" >> "$prompt"; fi
fi
# A run in parts is RUN/PART: the part's folder runs/RUN/PART holds its prompt, roster, keys or sockets and team-tools;
# names and labels use RUN-PART
label=${run//\//-}
# POG_PROXY (http://127.0.0.1:PORT, POG_NETGATE=1): this agent's shell and CLI through the run's network
# gate (only the CLI's own hosts), set in the launch's own environment only (Grok, Muse, agy)
proxy_env=""
if [ -n "${POG_PROXY:-}" ]; then
  proxy_env="HTTPS_PROXY=$POG_PROXY HTTP_PROXY=$POG_PROXY ALL_PROXY=$POG_PROXY https_proxy=$POG_PROXY http_proxy=$POG_PROXY all_proxy=$POG_PROXY NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1"
fi
name="pog-${POG_WS:-$world}-$label"
allow='"Read", "Grep", "Glob", "Edit(/**)", "Write(/**)", "Bash(./fh:*)", "Bash(./shot:*)", "Bash(echo:*)",
              "Bash(sleep:*)", "Bash(date:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(grep:*)",
              "Bash(python3:*)", "Bash(jq:*)", "Bash(ls:*)", "Bash(wc:*)", "Bash(rg:*)", "Bash(sort:*)"'
# Compaction settings per model: agent/context.tsv, applied by tools/context.py (docs/CONTEXT-NOTES.md).
compact_rule='After compaction, use a supplied recovery brief; if none arrived, read notes.md. Read deadline.txt before acting.'
[ "${POG_CONTINUOUS:-0}" != 1 ] || compact_rule='After compaction, use a supplied recovery brief; if none arrived, read notes.md. Check status and chat before acting.'

# Claude-style settings: Claude Code uses the sandbox; Grok Build reads the same file for its allowlist.
claude_settings() {
  mkdir -p "$dir/.claude"
  # ~/.config/pog holds the OBS password, the YouTube stream key and every world's RCON password; fh gets its one key
  # from runs/RUN/.keys (tools/new-run.sh). Claude Code reads "~/" in Read rules, Grok Build only absolute paths.
  # POG_BROKER=1: fh talks to the RCON broker's socket for this bot; the sandbox allows that one Unix socket.
  local sockets=""
  [ "${POG_BROKER:-0}" = 1 ] && sockets=", \"allowUnixSockets\": [\"$(dirname "$dir")/.sock/${POG_BOT:-$(basename "$dir")}.sock\"]"
  # Earlier runs' key copies (runs/*/.keys) hold the same world passwords: denied, apart from this run's own while
  # fh reads it (no broker). Rules in both forms: Claude Code reads "//" as absolute, Grok Build "/".
  local keys_read="" keys_rules="" k
  for k in "$root"/runs/*/.keys "$root"/runs/*/*/.keys; do
    [ -d "$k" ] || continue
    [ "${POG_BROKER:-0}" != 1 ] && [ "$k" = "$root/runs/$run/.keys" ] && continue
    keys_read="$keys_read, \"$k\""
    keys_rules="$keys_rules, \"Read(/$k/**)\", \"Read($k/**)\""
  done
  # Other runs' folders (their notes, chat and logs) are denied too, so a run reads as a first attempt (task-hosts5);
  # this run and the shifts it resumes (resumed-from, followed back) stay readable.
  # A run in parts (RUN/PART): the chain is of whole runs (runs/RUN/resumed-from), and in each of them every folder but
  # this part's is denied
  local top=${run%%/*} part="" t
  [ "$top" = "$run" ] || part=${run#*/}
  local chain=" $top " r=$top d
  while [ -f "$root/runs/$r/resumed-from" ]; do
    r=$(cat "$root/runs/$r/resumed-from")
    case "$chain" in *" $r "*) break ;; esac
    chain="$chain$r "
  done
  for d in "$root"/runs/*/; do
    d=${d%/}
    case "$chain" in *" ${d##*/} "*)
      if [ -n "$part" ]; then
        for t in "$d"/*/; do
          t=${t%/}
          [ -d "$t" ] && [ "${t##*/}" != "$part" ] || continue
          keys_read="$keys_read, \"$t\""
          keys_rules="$keys_rules, \"Read(/$t/**)\", \"Read($t/**)\""
        done
      fi
      continue ;; esac
    keys_read="$keys_read, \"$d\""
    keys_rules="$keys_rules, \"Read(/$d/**)\", \"Read($d/**)\""
  done
  # POG_DENY_READ: more folders no agent reads (space-separated absolute paths)
  for d in ${POG_DENY_READ:-}; do
    [ "${POG_ISOLATED:-0}" != 1 ] || continue  # filesystem scope enforces this without listing private paths in model settings
    keys_read="$keys_read, \"$d\""
    keys_rules="$keys_rules, \"Read(/$d/**)\", \"Read($d/**)\""
  done
  # POG_READ_SCOPE=1, a run in parts, Claude Code: Claude Code shows the model its sandbox settings and Read rules, so
  # the list above would name the run's other parts. Instead the shell reads nothing under ~/code or Dropbox but this
  # tree's shared files and this part's folder (and the same part of the runs it resumes), and the Read tool the same
  # paths (allow rules: no bare Read, Grep or Glob; the shell's grep, rg and ls stay).
  # (mt309 note-mt309-i) No keychain in the Bash sandbox; Claude Code reads its own login outside the sandbox.
  local filesystem="\"denyRead\": [\"$HOME/.config/pog\", \"$HOME/Library/Keychains\"$keys_read]" file_allow=$allow
  if [ "${POG_READ_SCOPE:-0}" = 1 ] && [ -n "$part" ] && [ "${1:-}" != nosandbox ]; then
    local roots="\"$HOME/code\"" readable="" f
    for f in "$HOME/Dropbox" "$HOME/Dropbox (Personal)"; do [ -e "$f" ] && roots="$roots, \"$f\""; done
    for f in "$root"/*; do [ "${f##*/}" = runs ] || readable="$readable \"$f\""; done
    for r in $chain; do readable="$readable \"$root/runs/$r/$part\""; done
    filesystem="\"denyRead\": [\"$HOME/.config/pog\", \"$HOME/Library/Keychains\", $roots], \"allowRead\": [$(echo $readable | sed 's/" "/", "/g')]"
    file_allow="$(for f in $readable; do f=${f//\"/}; [ -f "$f" ] && printf '"Read(/%s)", ' "$f" || printf '"Read(/%s/**)", ' "$f"; done)${allow#\"Read\", \"Grep\", \"Glob\", }"
    keys_rules=""
  elif [ "${POG_READ_SCOPE:-0}" = 1 ] && [ "${POG_ISOLATED:-0}" = 1 ] && [ "${1:-}" != nosandbox ]; then
    # (mt309) An isolated run (POG_ISOLATED): the whole tree is this team's (tools/mt/workspaces.py), so the shell and the Read tool
    # read it and nothing else under ~/code, Dropbox, the media folder or the CLIs' homes (rival trees, the operator's
    # checkout and reports, transcripts). No other team's path is named.
    local roots="\"$HOME/code\", \"$HOME/pog-media\", \"$HOME/.claude-profiles\", \"$HOME/.codex\"" f
    for f in "$HOME/Dropbox" "$HOME/Dropbox (Personal)"; do [ -e "$f" ] && roots="$roots, \"$f\""; done
    filesystem="\"denyRead\": [\"$HOME/.config/pog\", \"$HOME/Library/Keychains\", $roots], \"allowRead\": [\"$root\"]"
    file_allow="\"Read(/$root/**)\", ${allow#\"Read\", \"Grep\", \"Glob\", }"
    keys_rules=""
  fi
  local sandbox="\"sandbox\": {\"enabled\": true, \"autoAllowBashIfSandboxed\": true, \"allowUnsandboxedCommands\": false,
    \"network\": {\"allowLocalBinding\": true$sockets}, \"filesystem\": {$filesystem}},"
  [ "${1:-}" = nosandbox ] && sandbox=''   # Grok Build: allowlist only (its own sandbox flags differ)
  cat > "$dir/.claude/settings.json" <<EOS
{
  $sandbox
  "permissions": {
    "defaultMode": "dontAsk",
    "allow": [$file_allow],
    "deny": ["Read(~/.config/pog/**)", "Read($HOME/.config/pog/**)", "Edit(~/.config/pog/**)", "Edit($HOME/.config/pog/**)"$keys_rules]
  }
}
EOS
}

# Open a Herdr pane for a non-ai-session harness: a new tab, or beside an agent in POG_TAB.
new_pane() {
  if [ -n "${POG_TAB:-}" ]; then
    local anchor
    anchor=$(herdr pane list --workspace "${POG_TAB%%:*}" | python3 -c "import json,sys; t=sys.argv[1]; print([p['pane_id'] for p in json.load(sys.stdin)['result']['panes'] if p['tab_id']==t][-1])" "$POG_TAB")
    herdr pane split "$anchor" --direction right --cwd "$dir" --no-focus | python3 -c "import json,sys; print(json.load(sys.stdin)['result']['pane']['pane_id'])"
  else
    herdr tab create --workspace "${HERDR_WORKSPACE_ID:?run inside Herdr}" --label "$label" --cwd "$dir" --no-focus | python3 -c "import json,sys; print(json.load(sys.stdin)['result']['root_pane']['pane_id'])"
  fi
}

run_prepared() {
  local prepared=$2
  if [ "${POG_ISOLATED:-0}" = 1 ]; then
    python3 - "$2" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]);text=p.read_text()
guard='[ "${POG_SCOPE_ACTIVE:-}" = 1 ] || { echo "launch through the prepared process scope" >&2; exit 1; }\n'
p.write_text(text.replace('#!/usr/bin/env bash\n','#!/usr/bin/env bash\n'+guard,1))
PY
    if [ "${POG_PANE_WATCH:-0}" = 1 ]; then
      prepared="$dir/.$kind-watch.sh"
      printf '%s\n' '#!/usr/bin/env bash' "exec python3 '$root/tools/agent-watch-run.py' '$dir' '$2'" > "$prepared"
      chmod +x "$prepared"
    fi
    # (mt309 note-mt309-z16) an agy seat with its team's own signed-in home (POG_AGY_HOME, set per team by the launcher)
    local home_env=""
    [ "$kind" != agy ] || [ -z "${POG_AGY_HOME:-}" ] || home_env="POG_AGY_HOME='$POG_AGY_HOME' "
    # (note-mt309-z22) the run's own pinned agy copy, when the launcher names one
    [ "$kind" != agy ] || [ -z "${POG_AGY_BIN:-}" ] || home_env="${home_env}POG_AGY_BIN='$POG_AGY_BIN' "
    herdr pane run "$1" "${home_env}python3 '$root/tools/agent-scope.py' '$root' '${POG_PROXY:?isolated clients require their provider proxy}' '$prepared'" >/dev/null
  else herdr pane run "$1" "'$2'" >/dev/null; fi
}

case $kind in
  claude)
    model=${6:-opus} effort=${7:-low}
    route=${POG_ROUTE:-claude-b}
    claude_settings
    python3 "$root/tools/context.py" setup claude "$model" "$dir" >/dev/null
    python3 "$root/tools/clean-profile.py" claude "$dir"
    [ "$full" = 1 ] && python3 "$root/tools/full_tools.py" claude "$dir"
    [ -z "${POG_WEB_BLOCK:-}" ] || python3 "$root/tools/full_tools.py" web-block "$dir"
    # After context.py, which writes the hooks: the wait cap's SessionStart hook (tools/sleepcap/setup.py).
    python3 "$root/tools/sleepcap/setup.py" claude "$dir"
    # (d27 batch275 HW) the team's ground rules in AGENTS.md (CLAUDE.md links to it), which Claude Code loads at the start
    # and after each compaction, as for Codex below; fh keeps the section current (host/rules.ts)
    { "$dir/fh" call ground_rules >/dev/null 2>&1 && python3 "$root/tools/brief.py" rules "$dir" >/dev/null; } || true
    # Started directly instead of through ai-session, which cannot pass flags: with the same environment ai-session
    # sets for the route (CLAUDE_CONFIG_DIR = the route's root, except for the default profile, and no API keys), plus
    # no MCP servers but our own (the user-scope cube-local leaked in smoke-2145), no Claude in Chrome, no skills.
    croot=$(/Users/owner/.local/bin/ai-session routes | awk -v r="$route" '$1 == r && $2 == "claude" {print $NF}')
    test -n "$croot" || { echo "unknown Claude route $route" >&2; exit 1; }
    cenv="-u CLAUDE_CONFIG_DIR"; [ "$route" = claude ] || cenv="CLAUDE_CONFIG_DIR='$croot'"
    pane=$(new_pane)
    # $claude_unset, $claude_vars and $claude_flags: tools/profile-flags.sh.
    # $sleepcap_run: shell and Python waits capped at 60 s (profile-flags.sh).
    # (note-mt309-x) $proxy_env: Claude Code's own traffic through the run's network gate (POG_PROXY), as agy and Codex
    # The command goes in DIR/.claude-run.sh, as Grok's does: the pane's terminal takes lines of at most 1024 bytes.
    printf '%s\n' '#!/usr/bin/env bash' "cd '$dir' || exit 1" \
      "exec env $claude_unset $cenv $claude_vars $proxy_env '$sleepcap_run' /Users/owner/.local/bin/claude --model $model --effort $effort $claude_flags \"\$(cat '$prompt')\"" > "$dir/.claude-run.sh"
    chmod +x "$dir/.claude-run.sh"
    herdr pane run "$pane" "'$dir/.claude-run.sh'" >/dev/null
    ;;
  codex)
    model=${6:-gpt-6-astra} effort=${7:-low}
    if [ "${POG_ISOLATED:-0}" = 1 ]; then
      # (mt309) An isolated Codex player (POG_ISOLATED): tools/agent-scope.py's process scope with the POG Codex home (its own device
      # login; ~/.codex and its auth.json are never read or copied), Codex's own sandbox off (macOS refuses a nested
      # profile), provider traffic through the run's network gate, the shell's network only the tree's broker socket.
      codex_home=${POG_CODEX_HOME:-$HOME/.pog-codex/home}
      [ -f "$codex_home/auth.json" ] || { echo "$codex_home has no login: CODEX_HOME=$codex_home codex login --device-auth (once, by the owner)" >&2; exit 1; }
      python3 "$root/tools/context.py" setup "$kind" "$model" "$dir" >/dev/null
      { "$dir/fh" call ground_rules >/dev/null 2>&1 && python3 "$root/tools/brief.py" rules "$dir" >/dev/null; } || true
      python3 "$root/tools/clean-profile.py" "$kind" "$dir"
      python3 "$root/tools/sleepcap/setup.py" codex "$dir"
      # (s1cx) its JSON reply to stderr: the caller reads the pane and tab from this script's stdout
      python3 "$root/tools/codex_pog_home.py" trust "$codex_home" "$dir" >&2
      pane=$(new_pane)
      # (cp29a, note-mt309-z52) POG_CODEX_BIN: the run's own Codex binary (a POG-only copy under ~/.pog-codex/bin, which
      # agent-scope lets a Codex seat read); default the owner's brew install
      codex_bin=${POG_CODEX_BIN:-/opt/homebrew/bin/codex}
      [ -x "$codex_bin" ] || { echo "POG_CODEX_BIN $codex_bin is not an executable" >&2; exit 1; }
      printf '%s\n' '#!/usr/bin/env bash' "cd '$dir'" "${proxy_env:+export $proxy_env}" \
        "exec '$codex_bin' -C '$dir' -m '$model' -c 'model_reasoning_effort=\"$effort\"' -s danger-full-access -c 'approval_policy=\"never\"' -- \"\$(cat '$prompt')\"" \
        > "$dir/.codex-run.sh"
      chmod +x "$dir/.codex-run.sh"
      run_prepared "$pane" "$dir/.codex-run.sh"
    else
    args=(--route "${POG_ROUTE:-codex-b}" --model "$model" --thinking "$effort" --sandbox workspace-write --network --approval never)
    # ai-session passes no extra flags or env, so compaction settings go in the workspace's own config.
    python3 "$root/tools/context.py" setup "$kind" "$model" "$dir" >/dev/null
    # (d26 batch250 BC) POG_CODEX_HOOKS=1: tool hooks that record each call in .tool-call.json (the busy notice). Codex
    # runs a project hook only once the route's config.toml (~/.codex, ~/.codex-account-b) trusts it, so this writes
    # there: off by default. The result goes to the run's start.log.
    if [ "${POG_CODEX_HOOKS:-0}" = 1 ]; then
      { printf '%s %s: ' "$(date +%H:%M:%S)" "$player"; python3 "$root/tools/codex_hooks.py" setup "$dir" "${POG_ROUTE:-codex-b}" 2>&1 | tail -1; } \
        >> "$(dirname "$dir")/start.log" || true
    fi
    # (d20 batch50 E2) Codex re-injects only AGENTS.md after a compaction: the team's ground rules go in it (a
    # ground_rules read files them in .ground_rules.json; fh keeps the section current when they change)
    { "$dir/fh" call ground_rules >/dev/null 2>&1 && python3 "$root/tools/brief.py" rules "$dir" >/dev/null; } || true
    python3 "$root/tools/clean-profile.py" "$kind" "$dir"
    # ai-session passes no environment: the wait cap goes in the workspace config's shell environment.
    python3 "$root/tools/sleepcap/setup.py" codex "$dir"
    # POG_SHELL_NET=socket (POG_BROKER=1): the shell reaches only this bot's broker socket, by Codex's own network proxy
    # and a permission profile in the workspace config; without --sandbox and --network, which would override it
    if [ "${POG_SHELL_NET:-}" = socket ] && [ "${POG_BROKER:-0}" = 1 ]; then
      args=(--route "${POG_ROUTE:-codex-b}" --model "$model" --thinking "$effort" --approval never)
      python3 "$root/tools/full_tools.py" codex-socket-only "$dir" "$(dirname "$dir")/.sock/${POG_BOT:-$player}.sock"
    fi
    # (d29 batch331 LS) through tools/ai-session-spawn.sh: a pane whose shell missed ai-session's 20 s is waited for
    # and the manifest run there (shift96 and shift97 failed on it); it prints the pane, or exits 1 with the output
    pane=$("$root/tools/ai-session-spawn.sh" "${args[@]}" -C "$dir" --name "$name" --herdr tab --prompt-file "$prompt" --start)
    tab=$(herdr pane get "$pane" | python3 -c "import json,sys; d=json.load(sys.stdin)['result']; print(d.get('pane',d)['tab_id'])")
    if [ -n "${POG_TAB:-}" ]; then
      anchor=$(herdr pane list --workspace "${POG_TAB%%:*}" | python3 -c "import json,sys; t=sys.argv[1]; print([p['pane_id'] for p in json.load(sys.stdin)['result']['panes'] if p['tab_id']==t][-1])" "$POG_TAB")
      herdr pane move "$pane" --tab "$POG_TAB" --split right --target-pane "$anchor" --no-focus >/dev/null
      herdr tab close "$tab" >/dev/null 2>&1 || true
      tab=$POG_TAB
    else
      herdr tab rename "$tab" "$label" >/dev/null 2>&1 || true
    fi
    fi
    ;;
  grok)
    model=${6:-grok-4.7} effort=${7:-low}
    claude_settings nosandbox
    [ -z "${POG_WEB_BLOCK:-}" ] || python3 "$root/tools/full_tools.py" web-block "$dir"   # Grok reads the same rules
    ctx_env=$(python3 "$root/tools/context.py" setup grok "$model" "$dir")
    # Run-local GROK_HOME; the owner's login must last the run plus 15 minutes (tools/grok-home.py refreshes it).
    home_env=$(python3 "$root/tools/grok-home.py" setup "$dir" $((minutes * 60 + 900)))
    [ "$full" = 1 ] && grok_allow="$grok_allow $(python3 "$root/tools/full_tools.py" grok-args "$dir")"
    pane=$(new_pane)
    # --rules is part of the system prompt, which compaction keeps. $grok_env, $grok_allow, $grok_bin:
    # tools/profile-flags.sh. Started from a script: the full command is about 1,450 characters, and typed into a
    # pane whose shell is not ready yet, input past the terminal's 1,024-byte line limit can be cut (smoke-l4g's
    # Grok never started). grok-start.log shows that the script ran.
    grok_run_script "$dir" "$home_env $ctx_env $proxy_env '$sleepcap_run'" "$model" "$effort" "$prompt" "$compact_rule"
    run_prepared "$pane" "$dir/.grok-run.sh"
    ;;
  agy)
    model=${6:-gemini-3.8-flash-high}
    pane=$(new_pane)
    limit=$(python3 "$root/tools/context.py" limit agy "$model")
    # Print-mode turns back to back until the deadline. No --sandbox: it blocked ./fh (its target is outside the
    # workspace) and the model bypassed it on 576 calls in shake1 (auto-approved), so it only cost time.
    # agy has no compaction threshold setting (it compacts near 280K): past the limit, the next turn starts a fresh
    # conversation that picks up from notes.md. The check runs only between turns, and one turn can last the hour
    # (shake2: 53 minutes); agy's own compaction covers that case.
    agy_loop_script
    run_prepared "$pane" "$dir/.agy-loop.sh"
    ;;
  muse)
    model=${6:-muse-spark-1.3} effort=${7:-low}
    ctx_args=$(python3 "$root/tools/context.py" setup muse "$model" "$dir")   # -c context_compaction.* options
    clean_args=$(python3 "$root/tools/clean-profile.py" muse "$dir")         # -c 'hooks={}'; $muse_env: profile-flags.sh
    # The outer process scope covers native tools and all descendants. macOS
    # refuses a nested sandbox-exec; keep one enforced boundary for this route.
    [ "${POG_ISOLATED:-0}" != 1 ] || clean_args="$clean_args -c context.foreign_personal_rules=false -c context.foreign_personal_skills=false --disable-sandbox"
    [ -z "${POG_WEB_BLOCK:-}" ] || clean_args="$clean_args $(python3 "$root/tools/full_tools.py" muse-web-off)"
    pane=$(new_pane)
    muse_client=muse
    muse_prompt="\"\$(cat '$prompt')\""
    if [ "${POG_ISOLATED:-0}" = 1 ]; then
      muse_client="python3 '$root/tools/muse-local.py' '$prompt'"
      muse_prompt=""
    fi
    printf '%s\n' '#!/usr/bin/env bash' "cd '$dir'" "${proxy_env:+export $proxy_env}" \
      "exec env $muse_env '$sleepcap_run' $muse_client $ctx_args $clean_args --model $model --effort $effort --approval-mode never --sandbox-network enabled --trust-workspace $muse_prompt" \
      > "$dir/.muse-run.sh"
    chmod +x "$dir/.muse-run.sh"
    run_prepared "$pane" "$dir/.muse-run.sh"
    ;;
  *) echo "unknown kind $kind" >&2; exit 1 ;;
esac
[ -n "${tab:-}" ] || tab=$(herdr pane get "$pane" | python3 -c "import json,sys; d=json.load(sys.stdin)['result']; print(d.get('pane',d)['tab_id'])")
herdr pane rename "$pane" "$name" >/dev/null 2>&1 || true
# POG_WEB_BLOCK: what this harness's web tools and shell network allow, in DIR/.web-state (the launch logs it)
[ -z "${POG_WEB_BLOCK:-}" ] || python3 "$root/tools/full_tools.py" web-state "$dir" "$kind" >/dev/null

# First-run prompts we can answer: folder trust (we created it). POG_NO_WAIT=1 skips this so a team launch can start
# every pane first and clear all prompts in one pass (tools/start-team.sh).
[ "${POG_NO_WAIT:-}" = 1 ] || "$root/tools/clear-prompts.sh" 40 "$pane" "$dir" >/dev/null
echo "$pane $tab $dir"

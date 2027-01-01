#!/data/data/com.termux/files/usr/bin/bash
# rivia.sh: run RIVIA's MCP server on the tablet (Termux).
#
# One-time setup (Termux):
#   bash ~/storage/shared/rivia/rivia.sh install-cli
#   (puts `rivia` on PATH as $PREFIX/bin/rivia). Or:
#   echo "alias rivia='bash ~/storage/shared/rivia/rivia.sh'" >> ~/.bashrc && source ~/.bashrc
#
# Then:
#   rivia start     start the server, the tunnel and the watchdog in the background
#   rivia stop      stop all three
#   rivia status    is it running, does it answer locally and at mcp.rivia.observer
#   rivia test      run every test suite in tests/ (do this after editing rivia_auth.py)
#   rivia sched google-login  sign in to Google (Calendar read-only, and Drive file backup)
#   rivia sched events <day>  print primary-calendar events (today, tomorrow, weekday, or YYYY-MM-DD)
#   rivia sched signin-check  check Google sign-in now (the same check the server runs at 05:30)
#   rivia sched backup         back up Rivia's data and code to Drive (Antigravity runs it at 05:30); --force to push anyway
#   rivia logs      last lines of the server and tunnel logs
#   rivia body      her body signals: the last 5 readings (show), or take one now (once)
#   rivia body dials  the shadow dials (stress, confidence, caution, the pull she'd feel): last 5 rows
#   rivia body plan   Step 5 in shadow: how each of the last 7 chat days went (her misses vs everything)
#   rivia trust       Step 6 in shadow: your satisfaction, sure-by-area, flags, the off switch and recent actions
#   rivia trust kill  Step 6 off switch: every skill back to asking first, counting starts over (`rivia trust unkill`)
#   rivia reading   Step 7 in shadow: messages per situation, word list and Flash status, patterns, would-asks
#   rivia style     Step 8 in shadow: her would-be style, the steady-then-calmer plan, what she learned
#   rivia appraisal Step 3 in shadow: events, her would-be mood beside her real one, caution flags
#   rivia revoke    kill switch: revoke every app and admin token (sign in again in the app after)
#   rivia restart   stop + start (do this after editing any .py file)
#   rivia setup     make new secrets in ~/.rivia/.env (only if you have none)
#   rivia token     make the Rivia app's token (replaces the old one)
#   rivia admin-token  make the admin-door token (7 days; saved under ~/.rivia, not printed)
#   rivia install-cli  put `rivia` on PATH ($PREFIX/bin on Termux, else ~/.local/bin)

CODE="$HOME/storage/shared/rivia"   # the code you edit
VENV="$HOME/rivia-venv"             # Python packages (must stay in Termux home)
DATA="$HOME/rivia"                  # auth.db and logs (private, not shared storage)
LOGS="$DATA/logs"
PORT=8787
PUBLIC="https://mcp.rivia.observer/health"
WATCH_S="${RIVIA_WATCH_S:-60}"      # watchdog checks this often (seconds)
export PYTHONDONTWRITEBYTECODE=1    # no __pycache__ clutter in the shared folder

# The server modules live in five folders by job (reorganize, step 2). Every python call below finds them by
# name through PYTHONPATH: the code folder and core/ doors/ body/ mind/ memory/, ahead of any value already set.
# (rivia_server.py does the same for itself through rivia_paths.py.)
code_pythonpath() {  # $1 = a code folder
    export PYTHONPATH="$1:$1/core:$1/doors:$1/body:$1/mind:$1/memory${PYTHONPATH:+:$PYTHONPATH}"
}
code_pythonpath "$CODE"

mkdir -p "$LOGS"

die() { echo "rivia: $*" >&2; exit 1; }

load_venv() {
    [ -f "$VENV/bin/activate" ] || die "no venv at $VENV. Rebuild it (see README, 'Rebuild the venv')."
    # shellcheck disable=SC1091
    . "$VENV/bin/activate"
}

load_env() {
    local f
    for f in "$HOME/.rivia/.env" "$HOME/rivia/.env"; do
        if [ -f "$f" ]; then
            set -a; . "$f"; set +a
            return 0
        fi
    done
    die "no .env in ~/.rivia or ~/rivia. Run: rivia setup"
}

alive() {  # pidfile -> running AND still our process (a reused pid doesn't count)
    local p want
    [ -f "$1" ] && p="$(cat "$1")" && kill -0 "$p" 2>/dev/null || return 1
    case "$1" in
        *server.pid) want=rivia_server.py ;; *tunnel.pid) want=cloudflared ;; *watch.pid) want=watch-loop ;; *) return 0 ;;
    esac
    tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q "$want"
}

healthy() { curl -fsS -m 5 -o /dev/null "$1" 2>/dev/null; }  # URL answers 2xx within 5s

stray_servers() { pgrep -f '^[^ ]*python[^ ]* rivia_server\.py' ; }  # every rivia_server.py we run

kill_strays() {  # a rivia_server.py not in server.pid (e.g. stopped/hung) would still hold :$PORT
    local p
    [ -n "$(stray_servers)" ] || return 0
    for p in $(stray_servers); do
        echo "server: killing stray rivia_server.py (pid $p)"; kill -CONT "$p" 2>/dev/null; kill "$p" 2>/dev/null
    done
    sleep 3
    for p in $(stray_servers); do kill -9 "$p" 2>/dev/null; done
}

kill_pid() {  # pidfile: stop it even if hung (SIGSTOPped or wedged), then drop the pidfile
    local p
    if alive "$1"; then
        p="$(cat "$1")"; kill -CONT "$p" 2>/dev/null; kill "$p" 2>/dev/null; sleep 3
        kill -0 "$p" 2>/dev/null && kill -9 "$p" 2>/dev/null
    fi
    rm -f "$1"
}

get() {  # get URL -> prints body or ERROR
    python - "$1" <<'EOF'
import sys, urllib.request
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=8).read().decode()[:200])
except Exception as e:
    print("ERROR", type(e).__name__, e)
EOF
}

start() {
    load_venv; load_env
    [ -f "$CODE/rivia_server.py" ] || die "can't see $CODE/rivia_server.py. Run termux-setup-storage."
    termux-wake-lock 2>/dev/null
    # Watchdog first, so a server or tunnel that fails to start below gets retried.
    if ! alive "$DATA/watch.pid"; then
        nohup bash "$0" watch-loop > /dev/null 2>&1 &
        echo $! > "$DATA/watch.pid"
        echo "watchdog: started (checks every ${WATCH_S}s)"
    fi
    if alive "$DATA/server.pid"; then
        echo "server: already running"
    else
        cd "$CODE" || die "can't cd to $CODE"
        kill_strays
        nohup python rivia_server.py --public >> "$LOGS/server.log" 2>&1 &
        echo $! > "$DATA/server.pid"
        sleep 4
        alive "$DATA/server.pid" || { tail -n 20 "$LOGS/server.log"; die "server didn't start (log above)"; }
        echo "server: started"
    fi
    if alive "$DATA/tunnel.pid"; then
        echo "tunnel: already running"
    else
        command -v cloudflared >/dev/null || die "cloudflared isn't installed (pkg install cloudflared)"
        # RIVIA_TUNNEL in .env names the tunnel; empty means ~/.cloudflared/config.yml decides.
        # --metrics pins cloudflared's local status page (127.0.0.1 only) to one port, so the body-signal
        # reader (emotion spec Step 4.1) always finds its edge-connection count there. RIVIA_TUNNEL_METRICS
        # in .env overrides it.
        nohup cloudflared tunnel --metrics "${RIVIA_TUNNEL_METRICS:-127.0.0.1:20241}" run ${RIVIA_TUNNEL:+"$RIVIA_TUNNEL"} \
            >> "$LOGS/tunnel.log" 2>&1 &
        echo $! > "$DATA/tunnel.pid"
        sleep 6
        alive "$DATA/tunnel.pid" || { tail -n 20 "$LOGS/tunnel.log"; die "tunnel didn't start (log above)"; }
        echo "tunnel: started"
    fi
    status
}

# Restarts the server or tunnel if either dies, the server if local /health fails
# RIVIA_WATCH_FAILS (3) checks in a row (hung), and the tunnel if public /health
# fails that often while local is fine. Started by `start`, stopped by `stop`.
watch_loop() {
    local lf=0 pf=0 max="${RIVIA_WATCH_FAILS:-3}" w="$LOGS/watch.log"
    while true; do
        sleep "$WATCH_S"
        if ! alive "$DATA/server.pid" || ! alive "$DATA/tunnel.pid"; then
            echo "$(date '+%F %T') server or tunnel down; restarting" >> "$w"
            ( start ) >> "$w" 2>&1; lf=0; pf=0; continue
        fi
        if healthy "http://127.0.0.1:$PORT/health"; then lf=0; else lf=$((lf + 1)); fi
        if [ "$lf" -ge "$max" ]; then
            echo "$(date '+%F %T') local /health failed $lf times; restarting server" >> "$w"
            kill_pid "$DATA/server.pid"; ( start ) >> "$w" 2>&1; lf=0; pf=0; continue
        fi
        [ "$lf" -eq 0 ] || continue
        if healthy "$PUBLIC"; then pf=0; else pf=$((pf + 1)); fi
        if [ "$pf" -ge "$max" ]; then
            echo "$(date '+%F %T') public /health failed $pf times; restarting tunnel" >> "$w"
            kill_pid "$DATA/tunnel.pid"; ( start ) >> "$w" 2>&1; pf=0
        fi
    done
}

stop() {
    local p
    for p in watch tunnel server; do
        if alive "$DATA/$p.pid"; then kill "$(cat "$DATA/$p.pid")" && echo "$p: stopped"; else echo "$p: wasn't running"; fi
        rm -f "$DATA/$p.pid"
    done
    termux-wake-unlock 2>/dev/null
}

status() {
    load_venv
    alive "$DATA/server.pid" && echo "server: running" || echo "server: NOT running"
    alive "$DATA/tunnel.pid" && echo "tunnel: running" || echo "tunnel: NOT running"
    alive "$DATA/watch.pid" && echo "watchdog: running" || echo "watchdog: NOT running"
    echo "local:  $(get "http://127.0.0.1:$PORT/health")"
    echo "public: $(get "$PUBLIC")"
}

# `rivia sched`: Google sign-in, calendar reads and the Drive backup (rivia_gcal.py). The scheduling commands went
# with scheduling (refactor piece 2, Dec 6). Resolve code next to this script (repo tablet/ on a dev box, or
# ~/storage/shared/rivia when the script is deployed there).
sched_code_and_python() {
    # Sets $code and $py, then cds to the code dir. Prefer the folder this
    # script lives in (run it with bash; shared storage is noexec).
    local here
    here="$(cd "$(dirname "$0")" && pwd)"
    if [ -f "$here/core/rivia_gcal.py" ]; then
        code="$here"
    elif [ -f "$CODE/core/rivia_gcal.py" ]; then
        code="$CODE"
    else
        die "can't see core/rivia_gcal.py next to $0 or in $CODE"
    fi
    [ "$code" = "$CODE" ] || code_pythonpath "$code"   # the copy we run finds its own modules first
    if [ -x "$VENV/bin/python" ]; then
        # shellcheck disable=SC1091
        . "$VENV/bin/activate"
        py=python
    elif command -v python3 >/dev/null; then
        py=python3
    elif command -v python >/dev/null; then
        py=python
    else
        die "no python3 (and no venv at $VENV)"
    fi
    cd "$code" || die "can't cd to $code"
}

sched_gcal() {
    sched_code_and_python
    if [ -z "${RIVIA_GOOGLE_CLIENT_ID:-}" ] || [ -z "${RIVIA_GOOGLE_CLIENT_SECRET:-}" ]; then
        load_env
    fi
    "$py" core/rivia_gcal.py "$@"
}

sched() {
    case "${1:-}" in
        google-login) sched_gcal "$@" ;;
        events)
            [ -n "${2:-}" ] || die 'usage: rivia sched events <day>'
            sched_gcal "$@"
            ;;
        signin-check) sched_gcal "$@" ;;
        backup) sched_gcal "$@" ;;
        *) die 'usage: rivia sched google-login | events <day> | signin-check | backup [--force]' ;;
    esac
}

# Put `rivia` on PATH. Writes a bash wrapper (not a symlink: shared storage
# is noexec on the tablet). Idempotent. Termux: $PREFIX/bin; else ~/.local/bin.
install_cli() {
    local here dest dir
    here="$(cd "$(dirname "$0")" && pwd)"
    [ -f "$here/rivia.sh" ] || die "can't see $here/rivia.sh"
    if [ -n "${PREFIX:-}" ]; then
        dir="$PREFIX/bin"
    else
        dir="$HOME/.local/bin"
    fi
    mkdir -p "$dir"
    dest="$dir/rivia"
    # Shared storage is mounted noexec on Android, so a symlink to the copy
    # there fails with "Permission denied". Write a small wrapper that runs
    # rivia.sh through bash instead (safe to re-run; replaces an old symlink).
    rm -f "$dest"
    printf '#!/usr/bin/env bash\nexec bash "%s/rivia.sh" "$@"\n' "$here" > "$dest"
    chmod 755 "$dest"
    echo "installed $dest (runs bash $here/rivia.sh)"
    case ":$PATH:" in
        *":$dir:"*) ;;
        *) echo "note: $dir is not on PATH yet; add it (Termux already has \$PREFIX/bin)." ;;
    esac
}

case "${1:-}" in
    start)   start ;;
    stop)    stop ;;
    restart) stop; sleep 1; start ;;
    status)  status ;;
    watch-loop) watch_loop ;;
    test)    load_venv
             here="$(cd "$(dirname "$0")" && pwd)"
             if [ -f "$here/tests/test_rivia_auth.py" ]; then testdir="$here"; else testdir="$CODE"; fi
             [ "$testdir" = "$CODE" ] || code_pythonpath "$testdir"
             cd "$testdir" || exit 1
             for t in tests/test_rivia_auth.py tests/test_public_e2e.py tests/test_gcal.py tests/test_signin_check.py tests/test_drive_backup.py tests/test_admin_door.py tests/test_hub.py tests/test_hub_mcp.py tests/test_app_login.py tests/test_core_split.py tests/test_emotion.py tests/test_changelog.py tests/test_acceptance.py tests/test_inject.py tests/test_emotion_app.py tests/test_layers.py tests/test_decay.py tests/test_dial.py tests/test_fade_log.py tests/test_drift_limits.py tests/test_label_layers.py tests/test_no_fear.py tests/test_step2_acceptance.py tests/test_drift.py tests/test_drift_weekly.py tests/test_fixed_logging.py tests/test_body_signals.py tests/test_body_collect.py tests/test_normal.py tests/test_stress.py tests/test_confidence.py tests/test_body_cap.py tests/test_caution.py tests/test_health.py tests/test_body_shadow.py tests/test_trend.py tests/test_trend_mood.py tests/test_goal_limits.py tests/test_usage.py tests/test_progress.py tests/test_progress_settings.py tests/test_satisfaction.py tests/test_area_confidence.py tests/test_trust.py tests/test_trust_settings.py tests/test_trust_app.py tests/test_trust_shadow.py tests/test_reading.py tests/test_reading_flash.py tests/test_reading_settings.py tests/test_reading_app.py tests/test_style.py tests/test_style_settings.py tests/test_style_app.py tests/test_appraisal.py tests/test_appraisal_live.py tests/test_expression.py tests/test_appraisal_settings.py tests/test_appraisal_app.py tests/test_toggles.py tests/test_output_text.py tests/test_line_wait.py tests/test_memory.py tests/test_memory_life.py tests/test_dream.py tests/test_skills.py tests/test_skillbook.py tests/test_rules.py tests/test_builder.py tests/test_routines.py tests/test_jobs.py tests/test_agent_pause.py tests/test_speak.py tests/test_speak_settings.py tests/test_checkin_topics.py tests/test_checkin_proof.py tests/test_self_facts.py tests/test_earlier_today.py tests/test_live_memory.py tests/test_agent_usage.py tests/test_agent_risk.py tests/test_agent_jobs.py tests/test_live.py tests/test_embed.py tests/test_embed_worker.py tests/test_ping_resend.py tests/test_turn_context.py tests/test_turn_speed.py tests/test_introspect_mood.py tests/test_delivery.py tests/test_context.py tests/test_triggers.py tests/test_followups.py tests/test_activity.py tests/test_private_chat.py tests/test_context_triggers.py tests/test_sense.py tests/test_phone_paths.py tests/test_rivia_door.py tests/test_connectors.py connectors/calendar/tests/test_calendar.py connectors/gmail/tests/test_gmail.py connectors/maps/tests/test_maps.py tests/test_connectors_plumbing.py tests/test_connector_depends.py tests/test_connector_compat.py tests/test_connector_data.py tests/test_taint_label.py tests/test_agent_job_tool_text.py tests/test_blueprint_tool_text.py tests/test_blueprint_cooldown.py tests/test_wave1.py tests/test_adaptive.py tests/test_adaptive_unit.py tests/test_google_permissions.py tests/test_hard_limits.py tests/test_import.py tests/test_handoff.py tests/test_projects.py tests/test_notebooks.py tests/test_plugins.py tests/test_health_data.py tests/test_mail_watch.py tests/test_mail_limits.py tests/test_mail_sort.py tests/test_own_plugins.py tests/test_research.py tests/test_wave2.py tests/test_docs_connector.py connectors/files/tests/test_files.py tests/test_script_guard.py tests/test_scripts_connector.py connectors/scripts/tests/test_scripts.py tests/test_history.py tests/test_agent_plan.py tests/test_routine_trigger.py tests/test_action_gate.py tests/test_wave3.py tests/test_webhook.py tests/test_layout.py tests/test_after_outside_text.py tests/test_handoff_description.py tests/test_iron_repairs.py; do
                 if python "$t" > "$LOGS/test.log" 2>&1; then echo "$t: PASS"
                 else echo "$t: FAILED"; tail -n 15 "$LOGS/test.log"; exit 1; fi
             done ;;
    logs)    echo "== watchdog =="; tail -n 5 "$LOGS/watch.log" 2>/dev/null
             echo "== boot =="; tail -n 5 "$LOGS/boot.log" 2>/dev/null
             echo "== server =="; tail -n 25 "$LOGS/server.log" 2>/dev/null
             echo "== tunnel =="; tail -n 15 "$LOGS/tunnel.log" 2>/dev/null ;;
    revoke)  load_venv; cd "$CODE" && python core/rivia_auth.py revoke-all ;;
    setup)   load_venv; mkdir -p "$HOME/.rivia"; chmod 700 "$HOME/.rivia"
             [ -f "$HOME/.rivia/.env" ] && die "~/.rivia/.env already exists. Delete it first if you really want new secrets."
             umask 077; cd "$CODE" || exit 1
             if python core/rivia_auth.py setup > "$HOME/.rivia/.env.new"; then
                 mv "$HOME/.rivia/.env.new" "$HOME/.rivia/.env"
                 echo "Saved ~/.rivia/.env (RIVIA_JWT_KEY). Add the Google keys and RIVIA_LOGIN_EMAIL to it."
             else rm -f "$HOME/.rivia/.env.new"; die "setup failed; nothing saved"; fi ;;
    token)   load_venv; load_env; cd "$CODE" && python core/rivia_auth.py mint-token app "${2:-365}" ;;
    admin-token) load_venv; load_env; cd "$CODE" && python core/rivia_auth.py mint-token admin "${2:-7}" ;;
    sched)   sched "${@:2}" ;;
    drift)   load_venv; cd "$CODE" && python mind/rivia_drift_weekly.py "${@:2}" ;;
    dream)   load_venv; cd "$CODE" && python memory/rivia_dream.py "${@:2}" ;;
    body)    load_venv; cd "$CODE"
             if [ "${2:-}" = "dials" ]; then python body/rivia_body_shadow.py
             elif [ "${2:-}" = "plan" ]; then python mind/rivia_progress.py
             else python body/rivia_body_collect.py "${@:2}"; fi ;;
    trust)   load_venv; cd "$CODE" && python mind/rivia_trust_shadow.py "${@:2}" ;;
    reading) load_venv; cd "$CODE" && python mind/rivia_reading.py "${@:2}" ;;
    style)   load_venv; cd "$CODE" && python mind/rivia_style.py "${@:2}" ;;
    appraisal) load_venv; cd "$CODE" && python mind/rivia_appraisal.py "${@:2}" ;;
    install-cli) install_cli ;;
    *)       awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" ;;   # the header comment
esac

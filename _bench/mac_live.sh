#!/bin/bash
# hermes-agy live checks on macOS. Run in Terminal.app ON the Mac (the GUI
# session, where the login Keychain is unlocked), not over ssh.
# Output: ~/hermes-agy/_scratch/mac-live.log. Expects the repo at ~/hermes-agy
# with .venv-hermes (README) and agy in ~/.local/bin.
set -u
cd ~/hermes-agy || exit 1
mkdir -p _scratch
LOG=_scratch/mac-live.log
exec > >(tee "$LOG") 2>&1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
H=~/hermes-agy/_scratch/hermes-home
mkdir -p "$H/plugins/model-providers"
printf '_config_version: 56\nmodel:\n  default: "gemini-4-neon"\n  provider: "agy-acp"\n' > "$H/config.yaml"
ln -sfn ~/hermes-agy/agy_acp "$H/plugins/model-providers/agy-acp"
export HERMES_HOME="$H"
PY=.venv-hermes/bin/python
echo "== $(date) agy $(agy --version)"
echo "== agy usage (Keychain reachable?)"
agy usage --json | head -c 300; echo
echo "== live loop (plugin alone)"
timeout 300 $PY _bench/live_loop.py 2>&1 | tail -8
echo "== token files in the plugin's gemini dir (expect none on macOS)"
ls -la ~/.gemini-hermes-agy-oauth/antigravity-cli/ | grep -i token || echo none
echo "== real Hermes AIAgent"
timeout 500 $PY _bench/hermes_agent_run.py --toolsets file,terminal 2>&1 | tail -6
echo "== Hermes CLI oneshot + resume"
cd /tmp
OUT=$(timeout 300 ~/hermes-agy/.venv-hermes/bin/hermes chat -Q --oneshot -q "Pick a random fruit and reply with just its name." 2>&1)
echo "$OUT" | tail -4
SID=$(echo "$OUT" | sed -n 's/^session_id: //p' | tail -1)
[ -n "$SID" ] && timeout 300 ~/hermes-agy/.venv-hermes/bin/hermes chat -Q --oneshot --resume "$SID" -q "Which fruit did you pick? One word." 2>&1 | tail -3
echo "== DONE $(date)"

#!/usr/bin/env bash
# Sync code to the server, build, start, create missing tables, check health.
# usage: RG_HOST=root@<ip> RG_SSH_KEY=~/.ssh/key ./deploy.sh [service ...]   (no services = all)
set -euo pipefail
HOST=${RG_HOST:?set RG_HOST, e.g. root@134.199.138.56}
KEY=${RG_SSH_KEY:-$HOME/.ssh/id_ed25519}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
SSH="ssh -i $KEY -o BatchMode=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=10"
REPOS="RG_Gateway RG_Auth RG_User_Service RG_Chat RG_LLM_Service RG_Memory RG_Billing RG_Notifications RG_Agent_Engine RG_agent_architect RG_UnifiedLLMClient RG_Users_Invarients_SIM RG_Internal_Invarients_SIM DSID_Protocol RG_AST_analysis"

# Ship committed code only (HEAD), never uncommitted edits in the working tree: several sessions
# work in these folders, and half-finished changes must not reach production by accident.
STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
for repo in $REPOS; do
  dirty=$(git -C "$ROOT/$repo" status --porcelain --untracked-files=no | wc -l | tr -d ' ')
  [ "$dirty" != 0 ] && echo "note: $repo has $dirty uncommitted change(s); deploying HEAD $(git -C "$ROOT/$repo" rev-parse --short HEAD) without them"
  mkdir -p "$STAGE/$repo"
  git -C "$ROOT/$repo" archive HEAD | tar -x -C "$STAGE/$repo"
  rsync -az --delete -e "$SSH" --exclude '.env*' "$STAGE/$repo/" "$HOST:/home/deploy/$repo/"
done
rsync -az -e "$SSH" --exclude .env "$ROOT/RG_core/slim/" "$HOST:/home/deploy/RG_core/slim/"

# Start detached on the server, then follow its log (re-run the tail command if the connection drops).
$SSH "$HOST" "cd /home/deploy/RG_core/slim && rm -f deploy.done && (setsid nohup bash -c 'bash remote_deploy.sh $*; echo exit \\$? > deploy.done' > deploy.log 2>&1 < /dev/null &)"
echo "remote deploy started; following /home/deploy/RG_core/slim/deploy.log"
$SSH "$HOST" "cd /home/deploy/RG_core/slim; tail -n +1 -f deploy.log & t=\$!; while [ ! -f deploy.done ]; do sleep 5; done; sleep 1; kill \$t; cat deploy.done"

#!/usr/bin/env bash
# Install this ops directory on the scheduler host and turn the timer on. setup-remote-builds.py
# copies it there and runs it as root. The old state file is renamed, never deleted: with an
# empty state nothing is due before the next monthly date, except the renewal of a channel
# that is about to expire.
set -euo pipefail
[[ $(id -u) == 0 ]] || { echo 'Administrator required' >&2; exit 1; }
[[ $# == 1 && $1 =~ ^[0-9a-f]{40}$ ]] || { echo 'Expected full source commit' >&2; exit 1; }
cd -- "$(dirname -- "$0")"
unit=rerime-release-watch credentials=/etc/rerime-release-watch
installed="/opt/rerime-release-watch/releases/$1/release_watch.py"
state=/var/lib/rerime-release-watch/state.json

if [[ -s $credentials/github-app.json && -s $credentials/github-app.pem ]]; then
  [[ -f /etc/systemd/system/$unit.service.d/github-app.conf ]] ||
    install -D -m 0644 github-app.conf "/etc/systemd/system/$unit.service.d/github-app.conf"
elif [[ ! -s $credentials/github-token ]]; then
  echo "No GitHub credential in $credentials. See docs/release-watcher.md. Nothing was changed." >&2
  exit 1
fi

systemctl stop "$unit.timer" 2>/dev/null || true
# A stopped timer can leave one run going; never replace code or state under it.
for _ in {1..40}; do
  [[ $(systemctl show -p ActiveState --value "$unit.service") == activating ]] || break
  sleep 5
done
if [[ -e $installed ]]; then
  cmp release_watch.py "$installed"
  ln -sfn "$(dirname -- "$installed")" /opt/rerime-release-watch/current
  systemctl daemon-reload
else
  bash install.sh "$1"
fi
python3 -I /opt/rerime-release-watch/current/release_watch.py --state /nonexistent --probe

# Only the daily watcher's state is set aside; a repeated setup keeps the monthly record.
if [[ -e $state ]] && ! grep -Eq '"(monthly_release|attempts_for)"' "$state"; then
  mv -- "$state" "${state%.json}-daily-$(date -u +%Y%m%dT%H%M%SZ).json"
fi
systemctl reset-failed "$unit.service" 2>/dev/null || true
if ! systemctl start "$unit.service"; then
  journalctl -u "$unit.service" -n 5 --no-pager -o cat >&2
  echo 'The first run failed, so the timer stays off.' >&2
  exit 1
fi
journalctl -u "$unit.service" -n 5 --no-pager -o cat | grep '"event"' || true
systemctl enable --now "$unit.timer"
systemctl list-timers "$unit.timer" --no-pager

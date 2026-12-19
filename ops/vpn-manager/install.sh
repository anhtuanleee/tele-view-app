#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $EUID != 0 || $# != 2 ]]; then
  echo "Usage: sudo bash ops/vpn-manager/install.sh CONTAINER COUNTRY"
  exit 1
fi
name=$1
country=$2
[[ $name =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$ && $country =~ ^[A-Z]{2}$ ]] || exit 2
cd "$(dirname "$(realpath "$0")")"
[[ -x /usr/bin/docker && -x /usr/bin/python3 && -f /etc/teleview/vpngate/custom.ovpn ]]
# Validate exact Compose container, firewall, mount, and no published port before install.
export VPN_MANAGER_CONTAINER="$name" VPN_MANAGER_COUNTRY="$country"
/usr/bin/python3 - <<'PY'
import manager, os
for path in (manager.CONFIG.parent.parent, manager.CONFIG.parent):
    manager.secure_path(path, directory=True)
manager.secure_path(manager.CONFIG)
_, health = manager.inspect(os.environ["VPN_MANAGER_CONTAINER"])
if health not in {"healthy", "unhealthy", "starting"}:
    raise SystemExit("Start existing gateway before installing manager")
print("Gateway validated:", health)
PY
envfile=/etc/teleview/vpn-manager.env
if [[ -e $envfile ]]; then
  if [[ -L $envfile ]] || ! cmp -s "$envfile" <(printf 'VPN_MANAGER_CONTAINER=%s\nVPN_MANAGER_COUNTRY=%s\n' "$name" "$country"); then
    echo "Existing manager config differs. Disable timer and review $envfile before changing it."
    exit 3
  fi
fi
# Avoid changing code during active recovery.
systemctl stop teleview-vpn-manager.timer 2>/dev/null || true
if systemctl is-active --quiet teleview-vpn-manager.service; then
  echo "Recovery is in progress. Wait for completion, then rerun this installer."
  exit 4
fi
install -d -m 0755 /usr/local/lib/teleview-vpn-manager
install -m 0644 manager.py /usr/local/lib/teleview-vpn-manager/manager.py
install -m 0644 teleview-vpn-manager.service teleview-vpn-manager.timer /etc/systemd/system/
if [[ ! -e $envfile ]]; then
  printf 'VPN_MANAGER_CONTAINER=%s\nVPN_MANAGER_COUNTRY=%s\n' "$name" "$country" > "$envfile"
fi
chown root:root "$envfile"
chmod 0600 "$envfile"
systemctl daemon-reload
systemctl enable --now teleview-vpn-manager.timer
systemctl list-timers teleview-vpn-manager.timer --no-pager

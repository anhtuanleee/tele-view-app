#!/bin/sh
# No Docker socket, no host PID namespace. A config update exits this container;
# its existing Docker restart policy starts Gluetun with the new snapshot.
set -eu
umask 077
config=/managed-config/custom.ovpn
snapshot=/gluetun/custom.ovpn
health_dir=/managed-health
child=
loaded=none
ip_file=/tmp/gluetun/ip
last_ip_file=$health_dir/last-public-ip
seen_ip=
last_status=starting
hash_file() {
    sha256sum "$1" | cut -d ' ' -f 1
}
publish() {
    printf '%s %s %s\n' "$1" "$loaded" "$(date +%s)" > "$health_dir/.status.tmp"
    mv -f "$health_dir/.status.tmp" "$health_dir/status"
}
# Gluetun writes the public IP it observes when connected. No extra requests.
read_ipv4() {
    [ -f "$1" ] && [ ! -L "$1" ] || return 1
    value=$(head -c 64 "$1") || return 1
    case "$value" in ''|*[!0-9.]*) return 1 ;; esac
    printf '%s\n' "$value" | awk -F. 'NF == 4 {
        for (i=1; i<=4; i++) if ($i !~ /^[0-9]+$/ || length($i)>3 || $i>255) exit 1
        print; ok=1
    } END {if (!ok) exit 1}'
}
observe_ip() {
    current=$(read_ipv4 "$ip_file") || return 0
    [ "$current" != "$seen_ip" ] || return 0
    previous=$(read_ipv4 "$last_ip_file") || previous=none
    if [ "$previous" != none ] && [ "$current" != "$previous" ]; then
        echo "event=vpn.ip_changed old_ip=$previous new_ip=$current config_hash=$loaded"
    else
        echo "event=vpn.ip_observed ip=$current previous_ip=$previous config_hash=$loaded"
    fi
    seen_ip=$current
    # History is diagnostic only: failure to persist must not stop VPN.
    if printf '%s\n' "$current" > "$health_dir/.last-public-ip.tmp"; then
        mv -f "$health_dir/.last-public-ip.tmp" "$last_ip_file" || true
    fi
}
stop_child() {
    if [ -n "$child" ]; then
        kill -TERM "$child" 2>/dev/null || true
        # Bound shutdown, allowing Gluetun to close proxy and tunnel first.
        i=0
        while kill -0 "$child" 2>/dev/null && [ "$i" -lt 10 ]; do
            sleep 1
            i=$((i + 1))
        done
        kill -KILL "$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
        child=
    fi
}
shutdown() {
    publish stopping || true
    stop_child
    exit 0
}
trap shutdown TERM INT
chmod 0700 "$health_dir"
publish starting
# Manager copies the existing seed into its named volume exactly once.
while [ ! -s "$config" ]; do
    publish starting
    sleep 5
done
[ ! -L "$config" ] && [ -f "$config" ] || exit 1
cp "$config" "$snapshot"
chmod 0600 "$snapshot"
loaded=$(hash_file "$snapshot")
publish starting
# Avoid treating last process's IP file as a new observation.
rm -f "$ip_file" || true
/gluetun-entrypoint &
child=$!
started=$(date +%s)
while :; do
    # Compare on-disk candidate against the immutable snapshot actually loaded.
    if [ -f "$config" ] && [ ! -L "$config" ]; then
        wanted=$(hash_file "$config")
        if [ "$wanted" != "$loaded" ]; then
            echo "event=config_changed restarting_gateway reason=config_changed previous_hash=$loaded next_hash=$wanted"
            publish stopping
            stop_child
            exit 0
        fi
    fi
    if ! kill -0 "$child" 2>/dev/null; then
        # Keep reporting a failed config so the manager can recover even
        # when Gluetun exited before becoming healthy. No proxy is listening.
        status=unhealthy
        reason=child_exited
    elif timeout 5 /gluetun-entrypoint healthcheck >/dev/null 2>&1; then
        status=healthy
        reason=healthcheck_passed
    elif [ "$(($(date +%s) - started))" -lt 45 ]; then
        status=starting
        reason=startup_grace
    else
        status=unhealthy
        reason=healthcheck_failed
    fi
    if [ "$status" != "$last_status" ]; then
        echo "event=vpn.health_changed previous=$last_status status=$status reason=$reason config_hash=$loaded"
        last_status=$status
    fi
    publish "$status"
    if [ "$status" = healthy ]; then
        observe_ip || true
    fi
    sleep 5
done

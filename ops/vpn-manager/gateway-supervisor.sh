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
hash_file() {
    sha256sum "$1" | cut -d ' ' -f 1
}
publish() {
    printf '%s %s %s\n' "$1" "$loaded" "$(date +%s)" > "$health_dir/.status.tmp"
    mv -f "$health_dir/.status.tmp" "$health_dir/status"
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
/gluetun-entrypoint &
child=$!
started=$(date +%s)
while :; do
    # Compare on-disk candidate against the immutable snapshot actually loaded.
    if [ -f "$config" ] && [ ! -L "$config" ]; then
        wanted=$(hash_file "$config")
        if [ "$wanted" != "$loaded" ]; then
            echo "event=config_changed restarting_gateway"
            publish stopping
            stop_child
            exit 0
        fi
    fi
    if ! kill -0 "$child" 2>/dev/null; then
        # Keep reporting a failed config so the manager can recover even
        # when Gluetun exited before becoming healthy. No proxy is listening.
        status=unhealthy
    elif timeout 5 /gluetun-entrypoint healthcheck >/dev/null 2>&1; then
        status=healthy
    elif [ "$(($(date +%s) - started))" -lt 45 ]; then
        status=starting
    else
        status=unhealthy
    fi
    publish "$status"
    sleep 5
done

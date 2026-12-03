#!/bin/bash
# Runs inside the containers of the local testbed (docker-compose.yml).
#
#   container.sh build                                compile the code into /thesis/build
#   container.sh endpoint <router_ip> <subnet>...     routes to the other subnets through daisy, then wait
#   container.sh router                               daisy: bottleneck from $BOTTLENECK, then wait
#   container.sh shape <rate_mbit> <rtt_ms> <buffer_bdp>   change daisy's bottleneck
#   container.sh shape off                            remove it
#
# The bottleneck is the same as the one runner.py sets on the real testbed: rate limit
# (HTB) and drop-tail buffer (bfifo) toward donald, delay (netem) toward the senders.
set -euo pipefail

offloads_off() {
    for dev in $(ls /sys/class/net); do
        [ "$dev" = lo ] || ethtool -K "$dev" gro off gso off tso off 2>/dev/null || true
    done
}

shape() {
    for dev in to-mickey to-minnie to-donald; do
        tc qdisc del dev "$dev" root 2>/dev/null || true
    done
    if [ "${1:-off}" = off ]; then
        echo "bottleneck: none"
        return
    fi
    local rate=$1 rtt=$2 bdp=$3 buffer
    buffer=$(awk -v r="$rate" -v t="$rtt" -v b="$bdp" 'BEGIN { x = int(r * 125 * t * b); if (x < 4542) x = 4542; print x }')
    tc qdisc add dev to-donald root handle 1: htb default 10
    tc class add dev to-donald parent 1: classid 1:10 htb rate "${rate}mbit" ceil "${rate}mbit" burst 1600b cburst 1600b
    tc qdisc add dev to-donald parent 1:10 handle 10: bfifo limit "$buffer"
    for dev in to-mickey to-minnie; do
        tc qdisc add dev "$dev" root netem delay "${rtt}ms" limit 100000
    done
    echo "bottleneck: ${rate} Mbit/s toward donald, buffer ${buffer} bytes, RTT +${rtt} ms"
}

case "${1:-}" in
build)
    cmake -S /thesis/apps -B /thesis/build -DCMAKE_BUILD_TYPE=Release -DPICOQUIC_FETCH_PTLS=ON
    cmake --build /thesis/build -j "$(nproc)"
    ;;
endpoint)
    router_ip=$2
    shift 2
    for net in "$@"; do
        ip route replace "$net" via "$router_ip"
    done
    offloads_off
    echo "$(hostname): $* via $router_ip"
    exec sleep infinity
    ;;
router)
    offloads_off
    # Unquoted on purpose: "100 50 1" becomes three arguments.
    shape ${BOTTLENECK:-off}
    exec sleep infinity
    ;;
shape)
    shift
    shape "$@"
    ;;
*)
    sed -n '2,10p' "$0" >&2
    exit 2
    ;;
esac

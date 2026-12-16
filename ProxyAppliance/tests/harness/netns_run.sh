#!/bin/bash
# Screen test of the live console in a throwaway network + mount namespace.
# Run as root:  unshare -n -m bash netns_run.sh <lib dir> <drive_console.py> <steps file> <wheels dir>
# Nothing here touches the host's network: interfaces, iptables and /run are private.
set -e
LIB="$1"; DRIVER="$2"; STEPS="$3"; WHEELS="$4"
mount -t tmpfs tmpfs /run
mount -t sysfs sysfs /sys
mkdir -p /run/systemd/resolve /run/fakebin
printf 'nameserver 1.1.1.1\n' > /run/systemd/resolve/resolv.conf
# Stand-ins for tools the ISO has but a test machine may not.
for tool in dnsmasq lldpcli networkctl; do
  printf '#!/bin/sh\necho "$0 $*" >> /run/fakebin/calls.log\nexit 0\n' > /run/fakebin/$tool
  chmod +x /run/fakebin/$tool
done
export PATH="/run/fakebin:$PATH"
ip link set lo up
ip link add eth0 type veth peer name peer0
ip link add eth1 type veth peer name peer1
ip link set peer0 up; ip link set peer1 up
ip link set eth0 up
ip addr add 192.168.50.10/24 dev eth0
ip addr add 192.168.50.1/24 dev peer0
ip route add default via 192.168.50.1
export PYTHONPATH="$(ls "$WHEELS"/pyte-*.whl):$(ls "$WHEELS"/wcwidth-*.whl)"
python3 "$DRIVER" "$LIB/console.py" "$STEPS" 2>&1
echo "--- calls to stand-in tools"
sort /run/fakebin/calls.log 2>/dev/null | uniq -c

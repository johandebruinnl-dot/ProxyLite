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
# A file stands in for the virtual floppy; the test machine's own disks stay out of sight.
truncate -s 1474560 /run/fd0
mkdir -p /run/noblock
cat > /run/console.py <<PY
import runpy, sys
from pathlib import Path
sys.path.insert(0, "$LIB")
import store
store.scan.__defaults__ = (Path("/run/fd0"), Path("/run/noblock"), Path("/dev"))
runpy.run_path("$LIB/console.py", run_name="__main__")
PY
python3 "$DRIVER" /run/console.py "$STEPS" 2>&1
# Optional: a "restart" with another steps file, after running \$BETWEEN.
if [ -n "$5" ]; then
  rm -rf /run/proxylite /run/systemd/network
  eval "$BETWEEN"
  python3 "$DRIVER" /run/console.py "$5" 2>&1
fi
echo "--- calls to stand-in tools"
sort /run/fakebin/calls.log 2>/dev/null | uniq -c

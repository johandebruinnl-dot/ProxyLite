#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

if ! command -v lb >/dev/null 2>&1; then
  echo "live-build is required. On Debian: apt-get install live-build." >&2
  exit 1
fi

chmod +x auto/config config/hooks/live/*.hook.chroot
lb clean --purge
./auto/config
lb build

mkdir -p output
ISO=$(find . -maxdepth 1 -type f -name 'proxylite-appliance-amd64*.iso' | head -n 1)
test -n "$ISO"
cp "$ISO" output/proxylite-appliance-amd64.iso
cp chroot/usr/share/doc/proxylite/package-manifest.tsv output/PACKAGES.tsv
cp chroot/usr/share/doc/proxylite/license-files.txt output/LICENSE-FILES.txt
tar -czf output/proxylite-appliance-source.tar.gz \
  --exclude='./output' \
  --exclude='./.build' \
  --exclude='./binary' \
  --exclude='./cache' \
  --exclude='./chroot' \
  .
(cd output && sha256sum \
  proxylite-appliance-amd64.iso \
  proxylite-appliance-source.tar.gz \
  PACKAGES.tsv \
  LICENSE-FILES.txt > SHA256SUMS.txt)

echo "Built $SCRIPT_DIR/output/proxylite-appliance-amd64.iso"

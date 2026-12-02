#!/bin/sh
# Recovery-only restoration of the IMMEDIATE pre-trial state. No Python required.
# Boot Recovery, mount/unlock the data volume; use --check before restoring.
set -eu
volume=''; check=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --volume) [ "$#" -ge 2 ] || exit 2; volume=$2; shift 2 ;;
    --check) check=1; shift ;;
    *) echo 'usage: recover.sh --volume /Volumes/<data volume> [--check]'; exit 2 ;;
  esac
done
[ -n "$volume" ] && [ -d "$volume" ] || { echo 'STOP: specify mounted data volume'; exit 2; }
base="$volume/Library/NullMoth/display-only-trial"
list="$base/backup/restore.list"
[ -s "$list" ] && [ ! -L "$list" ] || { echo 'STOP: no trial restore list'; exit 2; }
cmp -s "$list" "$base/backup-mirror/restore.list" || { echo 'STOP: restore list differs from mirror'; exit 3; }
tab=$(printf '\t')
count=0
# Validate every copy and every destination before writing anything.
while IFS="$tab" read -r key path mode; do
  case "$key" in ''|*[!A-Za-z0-9_-]*) echo 'STOP: invalid backup key'; exit 3 ;; esac
  case "$path" in
    /Library/Extensions/NVAccel.kext/Contents/MacOS/NVAccel|/Library/Extensions/NVAccel.kext/Contents/Info.plist|\
    /Library/Extensions/NVRMFB.kext/Contents/MacOS/NVRMFB|/Library/Extensions/NVRMFB.kext/Contents/Info.plist|\
    /Library/KernelCollections/AuxiliaryKernelExtensions.kc|/Library/LaunchDaemons/com.nullmoth.amd-display-relay.plist|\
    /Library/GPUBundles/nvmtl/nvrm610.conf|/Library/GPUBundles/nvmtl-allow.txt|\
    /Library/NullMoth/amd-relay/nvmtltest|/Library/NullMoth/amd-relay/libnvwait_probe.dylib|\
    /Library/NullMoth/amd-relay/manage-display-relay.py|/Library/NullMoth/amd-relay/installed.json|\
    /Library/NullMoth/amd-relay/install.py|/Library/NullMoth/amd-relay/recover.sh) ;;
    *) echo "STOP: unexpected target $path"; exit 3 ;;
  esac
  case "$mode" in 600|644|700|744|755) ;; *) echo 'STOP: unexpected mode'; exit 3 ;; esac
  [ -f "$base/backup/$key" ] && [ ! -L "$base/backup/$key" ] && [ ! -L "$base/backup-mirror/$key" ] \
    && cmp -s "$base/backup/$key" "$base/backup-mirror/$key" || { echo "STOP: damaged backup $key; nothing written"; exit 3; }
  target="$volume$path"; parent=$(dirname "$target")
  while :; do
    [ -d "$parent" ] && [ ! -L "$parent" ] || { echo 'STOP: missing or symlink destination parent'; exit 3; }
    [ "$parent" = / ] && break
    parent=$(dirname "$parent")
  done
  [ ! -L "$target" ] && [ ! -e "$target.nvd-trial-restore" ] && [ ! -L "$target.nvd-trial-restore" ] \
    || { echo "STOP: unsafe destination $target"; exit 3; }
  count=$((count + 1))
done < "$list"
[ "$count" -eq 14 ] || { echo "STOP: expected 14 files, got $count"; exit 3; }
echo "Verified immediate-baseline backup: $count files."
[ "$check" -eq 1 ] && exit 0
canonical=$(cd "$volume" && pwd -P)
case "$canonical" in /|/System/Volumes/Data) echo 'STOP: use --rollback in a normal boot; this restore is for Recovery'; exit 3 ;; esac
while IFS="$tab" read -r key path mode; do
  target="$volume$path"
  cp -p "$base/backup/$key" "$target.nvd-trial-restore"
  chmod "$mode" "$target.nvd-trial-restore"
  cmp -s "$base/backup/$key" "$target.nvd-trial-restore"
  mv -f "$target.nvd-trial-restore" "$target"
  echo "Restored $path"
done < "$list"
echo 'Immediate pre-trial driver, helper, service and kernel collection restored. Restart.'

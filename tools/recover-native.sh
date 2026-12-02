#!/bin/sh
# Restore the immediate working state of the native rewrite trial. Recovery only.
set -eu
volume='';check=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --volume) [ "$#" -ge 2 ] || exit 2;volume=$2;shift 2 ;;
    --check) check=1;shift ;;
    *) echo 'usage: recover-native.sh --volume /Volumes/<data volume> [--check]';exit 2 ;;
  esac
done
[ -n "$volume" ] && [ -d "$volume" ] || exit 2
base="$volume/Library/NullMoth/native-output-trial"
for directory in "$base" "$base/backup" "$base/backup-mirror"; do
  parent=$directory
  while :; do
    [ -d "$parent" ] && [ ! -L "$parent" ] || exit 3
    [ "$parent" = / ] && break
    parent=$(dirname "$parent")
  done
done
list="$base/backup/restore.list"
[ -f "$list" ] && [ ! -L "$list" ] && cmp -s "$list" "$base/backup-mirror/restore.list" || exit 3
tab=$(printf '\t');count=0
while IFS="$tab" read -r key path mode digest; do
  case "$key" in ''|*[!A-Za-z0-9_-]*) exit 3 ;; esac
  case "$path" in
    /Library/Extensions/NVRM.kext/Contents/Info.plist|/Library/Extensions/NVRM.kext/Contents/MacOS/NVRM|/Library/Extensions/NVRM.kext/Contents/_CodeSignature/CodeResources|\
    /Library/Extensions/NVRMFB.kext/Contents/Info.plist|/Library/Extensions/NVRMFB.kext/Contents/MacOS/NVRMFB|\
    /Library/Extensions/NVAccel.kext/Contents/Info.plist|/Library/Extensions/NVAccel.kext/Contents/MacOS/NVAccel|\
    /Library/Extensions/NVRMAGDC.kext/Contents/Info.plist|/Library/Extensions/NVRMAGDC.kext/Contents/MacOS/NVRMAGDC|\
    /Library/KernelCollections/AuxiliaryKernelExtensions.kc|/Library/LaunchDaemons/com.nullmoth.amd-display-relay.plist) ;;
    *) echo "Unexpected restore target: $path";exit 3 ;;
  esac
  case "$mode" in 600|644|700|744|755) ;; *) exit 3 ;; esac
  [ "${#digest}" -eq 64 ] || exit 3
  [ -f "$base/backup/$key" ] && [ ! -L "$base/backup/$key" ] && [ ! -L "$base/backup-mirror/$key" ] || exit 3
  cmp -s "$base/backup/$key" "$base/backup-mirror/$key" || { echo "Damaged backup: $key";exit 3; }
  actual=$(/usr/bin/openssl dgst -sha256 "$base/backup/$key" | awk '{print $NF}')
  [ "$actual" = "$digest" ] || { echo "Backup hash mismatch: $key";exit 3; }
  target="$volume$path";parent=$(dirname "$target")
  while :; do
    [ ! -L "$parent" ] || exit 3
    [ ! -e "$parent" ] || [ -d "$parent" ] || exit 3
    [ "$parent" = / ] && break
    parent=$(dirname "$parent")
  done
  [ ! -L "$target" ] && [ ! -e "$target.nvd-native-restore" ] && [ ! -L "$target.nvd-native-restore" ] || exit 3
  count=$((count+1))
done < "$list"
[ "$count" -eq 11 ] || { echo "Expected 11 restore files, got $count";exit 3; }
[ "$(cut -f1 "$list" | sort -u | wc -l | tr -d ' ')" -eq 11 ] || exit 3
[ "$(cut -f2 "$list" | sort -u | wc -l | tr -d ' ')" -eq 11 ] || exit 3
for name in NVDCore NVDisplayOnly; do
  path="$volume/Library/Extensions/$name.kext"
  [ ! -L "$path" ] && [ ! -e "$base/retired-$name.kext" ] || exit 3
done
echo 'Verified all 11 immediate-baseline files, mirror copies, SHA-256 and destinations.'
[ "$check" -eq 1 ] && exit 0
canonical=$(cd "$volume" && pwd -P)
case "$canonical" in /|/System/Volumes/Data) echo 'Use the native installer --rollback during normal boot.';exit 3 ;; esac
# All old bundles must be restored before the old KC can become bootable. Keep
# native bundles in place until that commit, including on an interrupted restore.
while IFS="$tab" read -r key path mode digest; do
  case "$path" in /Library/KernelCollections/AuxiliaryKernelExtensions.kc) continue ;; esac
  target="$volume$path";mkdir -p "$(dirname "$target")"
  cp -p "$base/backup/$key" "$target.nvd-native-restore"
  chmod "$mode" "$target.nvd-native-restore"
  cmp -s "$base/backup/$key" "$target.nvd-native-restore"
  mv -f "$target.nvd-native-restore" "$target"
done < "$list"
/bin/sync
while IFS="$tab" read -r key path mode digest; do
  case "$path" in /Library/KernelCollections/AuxiliaryKernelExtensions.kc) ;; *) continue ;; esac
  target="$volume$path";mkdir -p "$(dirname "$target")"
  cp -p "$base/backup/$key" "$target.nvd-native-restore"
  chmod "$mode" "$target.nvd-native-restore"
  cmp -s "$base/backup/$key" "$target.nvd-native-restore"
  /bin/sync
  mv -f "$target.nvd-native-restore" "$target"
  /bin/sync
done < "$list"
for name in NVDCore NVDisplayOnly; do
  path="$volume/Library/Extensions/$name.kext"
  if [ -e "$path" ]; then mv "$path" "$base/retired-$name.kext";fi
done
echo 'Immediate pre-native driver bundles, helper service and kernel collection restored. Restart.'

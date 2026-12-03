#!/usr/bin/env bash
# Nix supplies the build tools; the Apple compiler/SDK remains a host prerequisite.
# This launcher has no install, driver load/unload, system-setting or reboot action.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

nvd_action=${1:?missing Nix app action}
shift
nvd_project=$PWD
nvd_ogkm=
nvd_out=
nvd_pristine=
nvd_foundation=
nvd_deps=
nvd_firmware=
nvd_reuse=

usage() {
  printf '%s\n' \
    'Nix apps (Intel macOS only; no installation):' \
    '  nix run .#doctor [--project PATH]' \
    '  nix run .#verify [--project PATH]' \
    '  nix run .#verify-nootedred [--project PATH]' \
    '  nix run .#joint-deps -- --out NEW_PATH [--project PATH]' \
    '  nix run .#build-nootedred -- --deps PATH --firmware-source PATH --out NEW_PATH' \
    '  nix run .#build-joint -- --ogkm PATH --deps PATH --firmware-source PATH --out NEW_PATH' \
    '  nix run .#foundation -- --pristine PATH --out NEW_PATH [--project PATH]' \
    '  nix run .#rebuild-kms -- --foundation PATH [--project PATH]' \
    '  nix run .#build -- --ogkm PATH [--out NEW_PATH] [--project PATH]' \
    'The required upstream native inputs are vendored and hash-verified.' \
    'Apple CLT/SDK and NVIDIA sources are not downloaded or redistributed by these apps.'
}
stop() { printf 'STOP: %s\n' "$*" >&2; exit 2; }
while (($#)); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --project|--ogkm|--out|--pristine|--foundation|--deps|--firmware-source|--reuse-native)
      (($# >= 2)) || stop "missing value for $1"
      case "$1" in
        --project) nvd_project=$2 ;;
        --ogkm) nvd_ogkm=$2 ;;
        --out) nvd_out=$2 ;;
        --pristine) nvd_pristine=$2 ;;
        --foundation) nvd_foundation=$2 ;;
        --deps) nvd_deps=$2 ;;
        --firmware-source) nvd_firmware=$2 ;;
        --reuse-native) nvd_reuse=$2 ;;
      esac
      shift 2 ;;
    *) stop "unknown argument: $1" ;;
  esac
done

[[ -d "$nvd_project" ]] || stop 'project directory is missing'
nvd_project=$(cd "$nvd_project" && pwd -P)
[[ -f "$nvd_project/native/version.h" && -f "$nvd_project/build-native.py" ]] || stop 'run from the source checkout or use --project'
[[ $(/usr/bin/uname -s) == Darwin && $(/usr/bin/uname -m) == x86_64 ]] || stop 'only x86_64 macOS is supported'
nvd_sdk=$(/usr/bin/xcrun --sdk macosx --show-sdk-path) || stop 'install Apple Command Line Tools first'
[[ -f "$nvd_sdk/System/Library/Frameworks/Kernel.framework/Headers/IOKit/graphics/IOFramebuffer.h" ]] || stop 'Apple SDK kernel headers are missing'
nvd_root=$nvd_project/upstream
python3 "$nvd_project/prepare-native-core.py" --check-upstream
[[ -f "$nvd_root/build/build_nvrm.sh" ]] || stop 'upstream build scripts are missing'

new_output() {
  [[ -n "$nvd_out" ]] || stop '--out is required'
  nvd_out=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).absolute())' "$nvd_out")
  [[ ! -e "$nvd_out" && ! -L "$nvd_out" ]] || stop 'output must be a new path; existing output is preserved'
}
version_check() {
  [[ -f "$1/version.mk" ]] || stop 'NVIDIA version.mk is missing'
  grep -Eq '^NVIDIA_VERSION[[:space:]]*=[[:space:]]*620\.70\.06[[:space:]]*$' "$1/version.mk" || stop 'NVIDIA source must be version 620.70.06'
}

case "$nvd_action" in
  doctor)
    printf 'PASS: Intel macOS, Apple SDK kernel headers, hash-pinned upstream inputs\n'
    /usr/bin/xcrun clang --version
    python3 --version ;;
  verify)
    exec bash "$nvd_project/verify.sh" ;;
  verify-nootedred)
    exec python3 "$nvd_project/tools/verify-nootedred.py" ;;
  joint-deps)
    new_output
    exec python3 "$nvd_project/tools/prepare-joint-deps.py" --out "$nvd_out" ;;
  foundation)
    [[ -n "$nvd_pristine" && -d "$nvd_pristine" ]] || stop '--pristine source is required'
    nvd_pristine=$(cd "$nvd_pristine" && pwd -P)
    version_check "$nvd_pristine"
    new_output
    mkdir -p "$nvd_out"
    export NV_VERSION=620.70.06
    bash "$nvd_root/build/build_rm620.sh" "$nvd_out" "$nvd_pristine"
    bash "$nvd_root/build/build_kms620.sh" "$nvd_out"
    exec python3 "$nvd_project/rebuild-native-kms.py" "$nvd_out" ;;
  rebuild-kms)
    [[ -n "$nvd_foundation" && -d "$nvd_foundation" ]] || stop '--foundation is required'
    nvd_foundation=$(cd "$nvd_foundation" && pwd -P)
    version_check "$nvd_foundation/ogkm-620.70.06"
    exec python3 "$nvd_project/rebuild-native-kms.py" "$nvd_foundation" ;;
  build)
    [[ -n "$nvd_ogkm" && -d "$nvd_ogkm" ]] || stop '--ogkm with Darwin RM/NVKMS archives is required'
    nvd_ogkm=$(cd "$nvd_ogkm" && pwd -P)
    version_check "$nvd_ogkm"
    [[ -n "$nvd_out" ]] || nvd_out=$nvd_project/out/nix-native
    new_output
    exec python3 "$nvd_project/build-native.py" --ogkm "$nvd_ogkm" --out "$nvd_out" ;;
  build-nootedred)
    [[ -n "$nvd_deps" && -d "$nvd_deps" && -n "$nvd_firmware" && -d "$nvd_firmware" ]] || stop '--deps and --firmware-source are required'
    new_output
    exec python3 "$nvd_project/tools/build-nootedred.py" --deps "$nvd_deps" --firmware-source "$nvd_firmware" --out "$nvd_out" ;;
  build-joint)
    [[ -n "$nvd_deps" && -d "$nvd_deps" && -n "$nvd_firmware" && -d "$nvd_firmware" && -n "$nvd_ogkm" && -d "$nvd_ogkm" ]] || stop '--ogkm, --deps and --firmware-source are required'
    version_check "$nvd_ogkm"
    new_output
    nvd_extra=()
    [[ -z "$nvd_reuse" ]] || nvd_extra=(--reuse-native "$nvd_reuse")
    exec python3 "$nvd_project/tools/build-joint.py" --ogkm "$nvd_ogkm" --deps "$nvd_deps" --firmware-source "$nvd_firmware" --out "$nvd_out" "${nvd_extra[@]}" ;;
  *) usage; stop 'unknown action' ;;
esac

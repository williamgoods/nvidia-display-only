#!/bin/bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d /private/tmp/nvd-log-test.XXXXXXXX)
trap 'rm -rf "$WORK"' EXIT
xcrun clang -std=c11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -DNVD_LOG_CAPACITY=64 -I"$HERE/include" "$HERE/tests/test-log.c" -o "$WORK/test-log"
"$WORK/test-log" "$WORK/fixture.bin"
for native in test-native-targets test-upload-plan test-topology test-wsaa-state test-host-source test-gamma-table test-gamma-transaction; do
  xcrun clang -std=c11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
    -I"$HERE/native" "$HERE/tests/$native.c" -o "$WORK/$native"
  "$WORK/$native"
done
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/tests/gamma-mocks" -I"$HERE/native" -I"$HERE/include" \
  "$HERE/native/gamma-output.cpp" "$HERE/tests/test-gamma-output.cpp" -o "$WORK/test-gamma-output"
"$WORK/test-gamma-output"
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/tests/boundary-mocks" -I"$HERE/native" \
  "$HERE/native/kms-yield.cpp" "$HERE/tests/test-kms-yield.cpp" -o "$WORK/test-kms-yield"
"$WORK/test-kms-yield"
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/native" "$HERE/tests/test-pcie-link.cpp" -o "$WORK/test-pcie-link"
"$WORK/test-pcie-link"
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/native" -I"$HERE/upstream/kexts/NVRM/accel" \
  "$HERE/tests/test-pipeline-diagnostics.cpp" -o "$WORK/test-pipeline-diagnostics"
"$WORK/test-pipeline-diagnostics"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-pipeline-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-transaction-controller.py"
for adapter in test-host-resource test-framebuffer-resource; do
  xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
    -I"$HERE/tests/host-resource-mocks" -I"$HERE/native" -I"$HERE/upstream/kexts/NVRM/accel" \
    "$HERE/tests/$adapter.cpp" -o "$WORK/$adapter"
  "$WORK/$adapter"
done
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/native" "$HERE/tests/test-boot-diagnostics.cpp" -o "$WORK/test-boot-diagnostics"
"$WORK/test-boot-diagnostics"
xcrun clang++ -std=c++17 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
  -I"$HERE/tests/boot-diagnostic-mocks" -I"$HERE/native" \
  "$HERE/native/boot-diagnostics.cpp" "$HERE/tests/test-boot-emitter.cpp" -o "$WORK/test-boot-emitter"
"$WORK/test-boot-emitter"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-tools.py" "$WORK/fixture.bin"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-boot-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-gamma-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-gamma-controller.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-output-scheduling.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-scheduling-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-call-timing-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-boundary-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-boundary-controller.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-ce-progress.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-ce-log.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-framebuffer-controller.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-upstream-inputs.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-trial.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-native-recovery.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-native-update.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-joint-build.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tests/test-joint-recovery.py"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tools/decode-log.py" "$WORK/fixture.bin" > "$WORK/fixture.jsonl"
PYTHONDONTWRITEBYTECODE=1 python3 "$HERE/tools/analyze-log.py" "$WORK/fixture.jsonl" > "$WORK/analysis.json"
xcrun clang++ -std=c++17 -Wall -Wextra -Werror -fsyntax-only -I"$HERE/include" -x c++ - <<'CPP'
#include "display_log.h"
int main() {
    static NvdLogRing ring;
    NvdLogBatch batch;
    nvd_log_init(&ring);
    nvd_log_enable(&ring, 1);
    nvd_log_write(&ring, NvdLogRecord{});
    nvd_log_trigger(&ring, 0);
    return !nvd_log_read(&ring, 0, &batch);
}
CPP
echo 'PASS: log core, offline analysis and temporary-install recovery tests. Hardware output requires a separate reboot test.'

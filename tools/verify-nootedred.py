"""Host-only regression for the imported AMD display/source integration."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'NootedRed'
TESTS = ['test_patch_profiles.py', 'test_hardware_profiles.py', 'test_sequoia_section_compat.py',
         'test_display_coordinator_kext.py', 'test_display_cross_module_gate.py',
         'test_kernel_display_evidence.py', 'test_phase_timing.py', 'test_metal_topology.py',
         'test_display_plan_equivalence.py', 'test_ec_backlight_service.py']

if __name__ == '__main__':
    for test in TESTS:
        print('TEST', test, flush=True)
        subprocess.run([sys.executable, '-B', ROOT / 'tools' / test], cwd=ROOT, check=True)
    subprocess.run([sys.executable, '-B', ROOT / 'tools/test_display_cross_module_gate.py', '--sanitize'], cwd=ROOT, check=True)
    print('PASS: NootedRed host display/coordinator tests; hardware not exercised.')

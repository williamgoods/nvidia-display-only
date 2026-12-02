"""Rebuild NVKMS with Darwin returns, without the Linux-only external thunk ABI.

The upstream portability script currently passes -mfunction-return=thunk-extern
when compiling for Darwin. Its output imports Linux __x86_return_thunk, which XNU
does not provide. Use normal native Darwin code generation, as the RM archive
does, retaining all other compiler options including control-flow protection.
No empty thunk, unresolved-symbol allowance, or completion stub is introduced.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess


def build(foundation):
    tree=foundation/'ogkm-620.70.06';kms=tree/'src/nvidia-modeset'
    original=kms/'_out/Darwin_x86_64';out=kms/'_out/NVDarwin_x86_64'
    assert not out.exists();out.mkdir()
    commands=(original/'compile_cmds.sh').read_text().splitlines()
    assert commands and all('-mfunction-return=thunk-extern' in line for line in commands)
    commands=[line.replace(' -mfunction-return=thunk-extern','').replace('_out/Darwin_x86_64','_out/NVDarwin_x86_64') for line in commands]
    (out/'g_nvid_string.c').write_bytes((original/'g_nvid_string.c').read_bytes())
    (out/'compile_cmds.sh').write_text('\n'.join(commands)+'\n')
    def compile_one(pair):
        index,command=pair
        with (out/f'compile-{index}.log').open('w') as log:
            result=subprocess.run(['bash','-c',command],cwd=kms,stdout=log,stderr=subprocess.STDOUT)
        return index,result.returncode
    with ThreadPoolExecutor(max_workers=6) as pool:
        failures=[index for index,status in pool.map(compile_one,enumerate(commands)) if status]
    assert not failures,'Compile failures: '+repr(failures)
    objects=sorted(out.glob('*.o'));assert len(objects)==len(commands)
    subprocess.run(['xcrun','libtool','-static','-o',out/'libnvkms.a',*objects],check=True)
    imports=subprocess.check_output(['xcrun','nm','-u',out/'libnvkms.a'],stderr=subprocess.DEVNULL,text=True)
    assert 'x86_return_thunk' not in imports
    record=dict(objects=len(objects),failed=0,removedLinuxOnlyFlag='-mfunction-return=thunk-extern',
        retainedCFProtection=True,sha256=hashlib.sha256((out/'libnvkms.a').read_bytes()).hexdigest())
    (out/'build-state.json').write_text(json.dumps(record,indent=2)+'\n');print(json.dumps(record))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('foundation',type=Path)
    build(parser.parse_args().foundation.resolve())

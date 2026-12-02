"""Seal a first-boot experimental native package and its immediate baseline pins."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
import re

HERE=Path(__file__).resolve().parent
OLD=('NVRM','NVRMFB','NVAccel','NVRMAGDC')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def package(build,out):
    assert not out.exists();state=json.loads((build/'build-state.json').read_text())
    assert state['nativeCopyEngine'] and state['removedApplicationRMClients']
    log=(build/'root-preflight.log').read_text();start=log.index('{');end=log.rindex('}')+1
    preflight=json.loads(log[start:end]);assert preflight['result']=='passed'
    assert preflight['build']==str(build)
    for relative,digest in state['sha256'].items():assert sha(build/relative)==digest
    for name,bundle in [('NVDCore','local.nvdisplay.core'),('NVDisplayOnly','local.nvdisplay.output')]:
        text=subprocess.check_output(['/usr/bin/dwarfdump','--uuid',str(build/(name+'.kext')/'Contents/MacOS'/name)],text=True)
        uuid=re.search(r'UUID:\s+([A-F0-9-]+)',text,re.I)[1].upper()
        assert preflight['actual'][bundle]['uuid']==uuid,'Preflight does not describe these binaries'
    targets=[Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc'),Path('/Library/LaunchDaemons/com.nullmoth.amd-display-relay.plist')]
    for name in OLD:
        folder=Path('/Library/Extensions')/(name+'.kext')
        targets.extend(sorted(p for p in folder.rglob('*') if p.is_file()))
    assert len(targets)==11,'Review this machine baseline layout before packaging'
    baseline={}
    for index,path in enumerate(targets):
        assert path.is_file() and not path.is_symlink()
        for parent in path.parents:assert not parent.is_symlink()
        baseline[f'file-{index:02d}']=dict(path=str(path),sha256=sha(path),mode=stat.S_IMODE(path.stat().st_mode))
    out.mkdir(parents=True)
    for name in ('NVDCore','NVDisplayOnly'):shutil.copytree(build/(name+'.kext'),out/(name+'.kext'))
    for name in ('collect-native-log','build-state.json'):shutil.copyfile(build/name,out/name)
    for name in ('install-native.py','preflight-native.py','recover-native.sh','decode-log.py','analyze-log.py'):shutil.copyfile(HERE/name,out/name)
    (out/'baseline.json').write_text(json.dumps(baseline,indent=2)+'\n')
    (out/'preflight-evidence.json').write_text(json.dumps(preflight,indent=2)+'\n')
    (out/'collect-native-log').chmod(0o755)
    fixed='/Library/NullMoth/native-output-trial/staged/install-native.py'
    commands={
        '1-Install-Native.command':'sudo /usr/bin/python3 "$HERE/install-native.py" --install',
        '2-Capture-Native-60s.command':'sudo /usr/bin/python3 '+fixed+' --capture',
        '3-Rollback-Native.command':'sudo /usr/bin/python3 '+fixed+' --rollback'}
    for name,action in commands.items():
        path=out/name;path.write_text('#!/bin/bash\nset -uo pipefail\nHERE=$(cd "$(dirname "$0")" && pwd)\n'+action+'\nresult=$?\necho "Exit status: $result"\nread -r -p "Press Return to close this window…"\nexit "$result"\n');path.chmod(0o755)
    (out/'FIRST-BOOT-README.txt').write_text('''原生 HDMI/DP 重写版：首次开机实验

AMD 渲染，NVIDIA 只接收已完成的桌面快照、复制进私有显存并从 HDMI/DP 输出。
两个模块已编译并通过 root 离线内核缓存链接；尚未证明能进入桌面。
首次试验仅适用于当前 macOS 15.8.3、一台开机前已连接的外接显示器、BGRA8 SDR。
热插拔状态刷新和独立显示器 DPMS 尚未完成，系统睡眠/唤醒未验证。
先做固定连接的首次开机和桌面事务验证，不能当作日常稳定版本。

1. 1-Install-Native.command：核对封装和当前文件，建立两份备份和 Recovery
   入口，离线核对依赖/路径/版本/UUID 后，才替换磁盘上的模块和下一次开机缓存。
   当前显示助手继续运行到重启；不会热卸载或自动重启。保存工作后手动重启。
2. 重启后，回原 B 站加载页面并滚动，运行 2-Capture-Native-60s.command。
   它先核对已加载 UUID，拒绝旧 NVIDIA 模块混用，再录制 60 秒。
   回车标记一次迟钝。输出包含时序、CPU 采样、元数据和分析，不含网页或像素。
3. 3-Rollback-Native.command：恢复本次安装前的 3.1.907 工作状态，手动重启。
   它不调用旧诊断版的回退脚本；原来的 display-only-trial 备份继续保留。

进不了桌面：进入 Recovery，挂载/解锁数据卷后执行：
sh "/Volumes/<数据卷>/Library/NullMoth/native-output-trial/recover.sh" --volume "/Volumes/<数据卷>" --check
核对成功后去掉 --check 再执行，完成后重启。
恢复流程已在临时文件系统测试，尚未在真正 Recovery 环境中执行。

新后端只使用驱动自有快照和显存，必须通过整帧上传/回读比较才注册输出。
不确定的传输/扫描输出对象会保留到重启，不伪造完成或复用 front/previous。
NVIDIA 的 RM/GSP/NVKMS/固件仍是硬件基础；应用 Metal/Vulkan、助手和 AGDC
不在新输出路径中。没有更改 EFI、PAT、SIP、BAR 或启动参数。
这次是重写版首次硬件验证，目前不能承诺改善 CPU 负载下的跟手感。
''')
    entries={str(path.relative_to(out)):sha(path) for path in out.rglob('*') if path.is_file()}
    (out/'package-pins.json').write_text(json.dumps(entries,indent=2)+'\n')
    print(out)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('build',type=Path);parser.add_argument('out',type=Path)
    args=parser.parse_args();package(args.build.resolve(),args.out.resolve())

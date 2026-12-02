"""Seal an explicit native update without changing installed files or backups."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess

HERE=Path(__file__).resolve().parent
BASE=Path('/Library/NullMoth/native-output-trial')
EXT=Path('/Library/Extensions')
KC=Path('/Library/KernelCollections/AuxiliaryKernelExtensions.kc')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def package(build,out,target_version='0.1.2',baseline_version='0.1.1'):
    spec=importlib.util.spec_from_file_location('update_contract',HERE/'update-native.py')
    updater=importlib.util.module_from_spec(spec);spec.loader.exec_module(updater)
    contract=dict(targetVersion=target_version,baselineVersion=baseline_version)
    updater.contract_versions(contract)
    assert not out.exists()
    state=json.loads((BASE/'state.json').read_text());assert state['status']=='native_installed_restart_required'
    assert all(state['loadedAfterRestart'][b]['version']==baseline_version for b in ('local.nvdisplay.core','local.nvdisplay.output'))
    for name,digest in state['candidateFiles'].items():assert sha(Path(name))==digest,'State/file baseline mismatch'
    log=(build/'root-preflight.log').read_text();proof=json.loads(log[log.index('{'):log.rindex('}')+1])
    assert proof['result']=='passed' and proof['build']==str(build)
    manifest=json.loads((build/'build-state.json').read_text())
    for relative,digest in manifest['sha256'].items():assert sha(build/relative)==digest
    for name,bundle in [('NVDCore','local.nvdisplay.core'),('NVDisplayOnly','local.nvdisplay.output')]:
        text=subprocess.check_output(['/usr/bin/dwarfdump','--uuid',build/(name+'.kext')/'Contents/MacOS'/name],text=True)
        uuid=re.search(r'UUID:\s+([A-F0-9-]+)',text,re.I)[1].upper()
        assert proof['actual'][bundle]['uuid']==uuid and proof['actual'][bundle]['version']==target_version
    paths=sorted([*map(Path,state['candidateFiles']),KC,BASE/'state.json'])
    record={}
    for index,path in enumerate(paths):
        assert path.is_file() and not path.is_symlink()
        for parent in path.parents:assert not parent.is_symlink()
        record[str(path)]=dict(key=f'file-{index:02d}',sha256=sha(path),mode=stat.S_IMODE(path.stat().st_mode))
    out.mkdir(parents=True)
    for name in ('NVDCore','NVDisplayOnly'):shutil.copytree(build/(name+'.kext'),out/(name+'.kext'))
    for name in ('collect-native-log','build-state.json'):shutil.copyfile(build/name,out/name)
    for name in ('update-native.py','preflight-native.py','decode-log.py','analyze-log.py'):shutil.copyfile(HERE/name,out/name)
    if target_version in ('0.1.4','0.1.5','0.1.6'):shutil.copyfile(HERE/'analyze-boot-log.py',out/'analyze-boot-log.py')
    (out/'collect-native-log').chmod(0o755)
    (out/'baseline-current.json').write_text(json.dumps(record,indent=2)+'\n')
    (out/'preflight-evidence.json').write_text(json.dumps(proof,indent=2)+'\n')
    (out/'update-contract.json').write_text(json.dumps(contract,indent=2)+'\n')
    actions={
        f'1-Install-{target_version}.command':'sudo /usr/bin/python3 "$HERE/update-native.py" --install',
        f'2-Capture-{target_version}-60s.command':f'sudo /usr/bin/python3 /Library/NullMoth/native-output-trial/updates/{target_version}/staged/update-native.py --capture',
        '3-Restore-Working-3.1.907.command':'sudo /usr/bin/python3 /Library/NullMoth/native-output-trial/staged/install-native.py --rollback'}
    for name,action in actions.items():
        path=out/name;path.write_text('#!/bin/bash\nset -uo pipefail\nHERE=$(cd "$(dirname "$0")" && pwd)\n'+action+'\nresult=$?\necho "Exit status: $result"\nread -r -p "Press Return to close this window…"\nexit "$result"\n');path.chmod(0o755)
    diagnostic_note=('0.1.4 仅增强启动诊断，不是已验证的显示修复。新增 IOLog 记录客户端打开、资源初始化、\n'
        'prepare/map、源快照与 validate/perform 的进入/返回及真实结果；日志限流，\n'
        '没有记录不证明未执行。框架内部 transactionBegin/transactionEnd 返回码仍未覆盖。\n'
        '重启后若仍亮屏无图像，回到可启动的 AMD-only 系统，保留失败启动的准确时间；\n'
        '历史系统日志可分析失败启动，原有事件环本身不会跨重启保存。强制断电可能丢日志。\n'
        'analyze-boot-log.py 用于分析限定单次失败启动范围的文本日志。\n\n') if target_version=='0.1.4' else ''
    if target_version=='0.1.5':
        diagnostic_note=('0.1.5 补齐真实 framebuffer aperture 内存资源与独立 prepare/complete 生命周期。\n'
            '内存来自已有 console/handoff 扫描缓冲，不冒充 AMD 源或私有 DMA 目标；不强置 pipe active。\n'
            '新增 fb-memory-init/prepare/complete 与 fb-resource-prepare/complete 启动日志。\n'
            '只读检查和主机测试不等于外屏已恢复，仍需用户手动重启验证。\n\n')
    if target_version=='0.1.6':
        diagnostic_note=('0.1.6 在已出图的 0.1.5 基础上新增真实 Gamma/输出 LUT 与 SDR 桌面 post-gamma 事务支持。\n'
            '颜色请求、保存、原始提交结果、完成观察和失败分别记录，保留 LUT front/pending 退役与不确定资源隔离。\n'
            '主机测试和构建通过，不代表实机夜览生效。重启后先在静止桌面开关夜览、调节色温并核对颜色日志。\n'
            '仍限定 Darwin 24 x86_64 SDR；HDR/pregamma/post-CSC VID 事务不支持。\n\n')
    (out/'UPDATE-README.txt').write_text(f'''{target_version} 原生输出试验更新

{diagnostic_note}安装前核对 {baseline_version} 当前文件、缓存和状态，验证原来两份 3.1.907 备份与 Recovery。
再建立两份本次 {baseline_version} 更新备份，root 离线链接并核对实际安装路径/版本/UUID。
全部通过才提交修正版文件、正式缓存和匹配状态；失败则恢复安装前的 {baseline_version}。
不热加载/卸载驱动，不自动重启，不修改 EFI/PAT/SIP/BAR/启动参数。
当前 AMD 会话保持不变，保存工作后手动重启测试。

重启后运行 2-Capture-{target_version}-60s.command 记录 60 秒桌面/B 站负载。
如果外屏仍无图像，使用之前能启动的 AMD-only 方式进入系统，再运行
3-Restore-Working-3.1.907.command，可回到原来已工作的 3.1.907，随后手动重启。

Recovery 入口保持不变，恢复的是已工作的 3.1.907：
sh "/Volumes/<数据卷>/Library/NullMoth/native-output-trial/recover.sh" --volume "/Volumes/<数据卷>" --check
核对通过后去掉 --check 重新执行，再重启。

旧版的 GPU/GSP、自检、AGDC 拓扑、时序查询和 wsrv 握手成功仍不能证明桌面已到达。
0.1.3 修正真实 IOSurface CPU backing、行跨度、成对 pin、只读同步和锁后源身份检查。
保留真实 DMA 完成、缓冲退役及启动 surface 交回，不伪造 GPU 映射或像素有效位。
仍需实机确认桌面资源交接；服务启动、事务收到、首次翻转
分别记录；不会把“服务 ready”当作桌面已经显示。热插拔和独立显示器 DPMS
仍未完成，首次验证保持一台外接显示器固定连接。
''')
    pins={str(path.relative_to(out)):sha(path) for path in out.rglob('*') if path.is_file()}
    (out/'update-pins.json').write_text(json.dumps(pins,indent=2)+'\n');print(out)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('build',type=Path);parser.add_argument('out',type=Path)
    parser.add_argument('--target-version',default='0.1.2');parser.add_argument('--baseline-version',default='0.1.1')
    args=parser.parse_args();package(args.build.resolve(),args.out.resolve(),args.target_version,args.baseline_version)

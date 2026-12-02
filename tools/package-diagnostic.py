"""Seal a diagnostic build with this machine's explicitly recorded trial baseline."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def package(output):
    assert not json.loads((ROOT / 'baseline.json').read_text()).get('fixtureOnly'), 'Record a real local baseline before packaging; the public baseline is tests-only'
    def copy(source, name): shutil.copyfile(source, output / name)
    for source, name in [('trial.py', 'install-trial.py'), ('recover-trial.sh', 'recover-trial.sh'),
                         ('decode-log.py', 'decode-log.py'), ('analyze-log.py', 'analyze-log.py')]:
        copy(HERE / source, name)
    copy(ROOT / 'baseline.json', 'baseline.json')
    fixed = '/Library/NullMoth/display-only-trial/staged/install-trial.py'
    actions = {
        '1-Install-Trial.command': 'sudo /usr/bin/python3 "$HERE/install-trial.py" --install',
        '2-Capture-60s.command': 'sudo /usr/bin/python3 ' + fixed + ' --capture',
        '3-Rollback-Trial.command': 'sudo /usr/bin/python3 ' + fixed + ' --rollback'
    }
    for name, action in actions.items():
        path = output / name
        path.write_text('#!/bin/bash\nset -uo pipefail\nHERE=$(cd "$(dirname "$0")" && pwd)\n'
            + action + '\nresult=$?\necho "Exit status: $result"\nread -r -p "Press Return to close this window…"\nexit "$result"\n')
        path.chmod(0o755)
    (output / 'TRIAL-README.txt').write_text('''临时诊断试验（现有传输后端）

这不是已经移除 Metal/Vulkan 的原生 DMA 驱动，不承诺解决迟钝。
仅 NVAccel 升为 3.1.907，助手增加按需诊断；NVRMFB 与现用版本逐字节相同。
默认日志关闭。采集时使用 1 MiB 非阻塞事件环，批量导出至最多 4×16 MiB 的文件。

1. 双击 1-Install-Trial.command，在本机终端输入管理员密码。
   它先核对原版本、建立两份备份、验证恢复入口，然后离线链接并替换磁盘文件。
   安装成功后保存工作并手动重启。不会热卸载内核扩展，也不会自动重启。
2. 重启后，回到原 B 站首页，双击 2-Capture-60s.command。
   连续滚动并触发原有的页面加载；可回终端按回车记录一次迟钝标记。
   完成后会打印日志目录，里面有 metadata.json、events.jsonl、analysis.json。
   不记录网页内容、URL、键盘内容或屏幕像素；只记录阶段耗时、帧序号和计数。
3. 如要恢复试验前 3.1.906，双击 3-Rollback-Trial.command，然后手动重启。
   这个入口会等待显示助手退出并回到 CPU 复制，再恢复本次备份。

无法进入桌面：进入恢复模式，解锁并挂载数据卷，在终端执行（替换卷名）：
sh "/Volumes/<数据卷>/Library/NullMoth/display-only-trial/recover.sh" --volume "/Volumes/<数据卷>" --check
核对成功后去掉 --check 再运行，完成后重启。
恢复脚本只在临时目录测试过，未在真正恢复模式中运行过。

测量边界：快照时间包含线程被调度出去的时间；DMA 主机时间包含等待调度。
有效 GPU 时间独立统计。flip_submit 是提交返回，尚不能测到物理扫描输出时刻。
第一轮先定位瓶颈，不把提交频率或函数内耗时当成输入到显示的延迟。
''')
    pins = {str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(output.rglob('*')) if path.is_file() and path.name != 'trial-package.json'}
    (output / 'trial-package.json').write_text(json.dumps(pins, indent=2) + '\n')


if __name__ == '__main__': package(Path(sys.argv[1]).resolve())

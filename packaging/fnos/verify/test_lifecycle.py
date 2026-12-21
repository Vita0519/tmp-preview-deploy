#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用假 docker / 假 ss 跑 uninstall_callback 与 config_callback，验证真实行为。

静态检查只能证明「文件里有这行字」，证明不了「跑起来是这个结果」。
这里覆盖两条最危险的路：
  A. 卸载删数据 —— 删多了是事故，删少了是欺骗用户
  B. 改端口重建   —— 参数写错就是「图标能点、页面打不开」

跑法：py tmp_shots/test_fnos_cmd_behavior.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]  # verify -> fnos -> packaging -> 仓库根
CMD = ROOT / 'packaging' / 'fnos' / 'template' / 'cmd'
VER = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
BASH = shutil.which('bash') or 'bash'

ok = 0
fail = []


def check(name, cond, detail=''):
    global ok
    if cond:
        ok += 1
        print(f'  [ok] {name}')
    else:
        fail.append(name)
        print(f'  [!!] {name}' + (f' — {detail}' if detail else ''))


# 假 docker：把每次调用记进 $FAKE_LOG，按环境变量决定行为
FAKE_DOCKER = r'''#!/bin/bash
echo "docker $*" >> "$FAKE_LOG"
sub="$1"
case "$sub" in
  info) exit 0 ;;
  inspect)
      fmt=""; name=""
      shift
      while [ $# -gt 0 ]; do
          case "$1" in
            -f) fmt="$2"; shift 2 ;;
            --format) fmt="$2"; shift 2 ;;
            *) name="$1"; shift ;;
          esac
      done
      [ "$name" = "${FAKE_IMAGE_CONTAINER:-tmp-preview-fnos}" ] || exit 1
      case "$fmt" in
        *State.Running*) echo "${FAKE_RUNNING:-true}" ;;
        *) echo "{}" ;;
      esac
      exit 0
      ;;
  stop|rm|rmi|pull) exit 0 ;;
  compose)
      # compose 后面跟的参数原样进日志，测试断言用
      echo "compose-env TP_BIND_IP=${TP_BIND_IP:-<unset>} TP_SERVICE_PORT=${TP_SERVICE_PORT:-<unset>}" >> "$FAKE_LOG"
      exit 0
      ;;
  *) exit 0 ;;
esac
'''

# 假 ss：只输出 $FAKE_BUSY_PORTS 里列出的端口
FAKE_SS = r'''#!/bin/bash
echo "State Recv-Q Send-Q Local-Address:Port Peer-Address:Port"
for p in $FAKE_BUSY_PORTS; do
    echo "LISTEN 0 4096 0.0.0.0:$p 0.0.0.0:*"
done
exit 0
'''


def make_env(tmp: Path, busy_ports: str = '', running: str = 'true'):
    """造一个假 PATH，只拦截 docker / ss，其余命令走系统。"""
    bindir = tmp / 'bin'
    bindir.mkdir(exist_ok=True)
    for name, body in (('docker', FAKE_DOCKER), ('ss', FAKE_SS)):
        p = bindir / name
        p.write_text(body, encoding='utf-8', newline='\n')
        p.chmod(0o755)
    log = tmp / 'fake.log'
    log.write_text('', encoding='utf-8')
    env = dict(os.environ)
    # 只把假命令放最前，后面保留系统 PATH（脚本要用 awk/sed/grep/sleep/find）
    env['PATH'] = f'{bindir}:/usr/bin:/bin'
    env['FAKE_LOG'] = str(log)
    env['FAKE_BUSY_PORTS'] = busy_ports
    env['FAKE_RUNNING'] = running
    return env, log


def run(script: Path, env: dict, **extra):
    """Path 一律转成 posix 形式再传给 bash —— Windows 的反斜杠进了 shell 会被当转义符，
    rm/glob 直接失效，测出来的「没删掉」全是假警报。"""
    e = dict(env)
    for k, v in extra.items():
        e[k] = v.as_posix() if isinstance(v, Path) else str(v)
    return subprocess.run([BASH, str(script)], capture_output=True, text=True, env=e)


def new_tmp():
    d = Path(tempfile.mkdtemp(prefix='fnos-p0-'))
    var = d / 'var' / 'data'
    (var / 'backups').mkdir(parents=True)
    (var / 'projects').mkdir(parents=True)
    (var / 'db.sqlite3').write_text('fake-db', encoding='utf-8')
    (var / 'backups' / 'auto-20261204-030000.zip').write_text('bk1', encoding='utf-8')
    (var / 'backups' / 'auto-20261203-030000.zip').write_text('bk2', encoding='utf-8')
    (var / 'projects' / 'p1.html').write_text('<h1>x</h1>', encoding='utf-8')
    return d, var


# ==========================================================================
print('\n=== A. uninstall_callback：保留数据 ===')
tmp, pkgvar = new_tmp()
env, log = make_env(tmp)
r = run(CMD / 'uninstall_callback', env, TRIM_PKGVAR=pkgvar, wizard_delete_data='false',
        wizard_delete_image='false', TRIM_APPDEST=tmp / 'apps', TRIM_TEMP_LOGFILE='')
check('保留模式退出码 0', r.returncode == 0, r.stderr[:200])
check('保留模式：数据库还在', (pkgvar / 'db.sqlite3').exists())
check('保留模式：自动备份还在', (pkgvar / 'backups' / 'auto-20261204-030000.zip').exists())
check('保留模式：没有调用 docker rmi', 'rmi' not in log.read_text())

print('\n=== B. uninstall_callback：删除数据 ===')
tmp, pkgvar = new_tmp()
env, log = make_env(tmp)
r = run(CMD / 'uninstall_callback', env, TRIM_PKGVAR=pkgvar, wizard_delete_data='true',
        wizard_delete_image='false', TRIM_APPDEST=tmp / 'apps', TRIM_TEMP_LOGFILE='')
check('删除模式退出码 0', r.returncode == 0, r.stderr[:200])
check('删除模式：数据库没了', not (pkgvar / 'db.sqlite3').exists())
check('删除模式：上传文件没了', not (pkgvar / 'projects' / 'p1.html').exists())
check('删除模式：自动备份也没了（这是向导里明说过的）',
      not (pkgvar / 'backups' / 'auto-20261204-030000.zip').exists())
check('删除模式：数据目录本身保留', pkgvar.exists())

print('\n=== C. uninstall_callback：TRIM_PKGVAR 异常时不能动手 ===')
tmp, pkgvar = new_tmp()
env, log = make_env(tmp)
r = run(CMD / 'uninstall_callback', env, TRIM_PKGVAR='/', wizard_delete_data='true',
        wizard_delete_image='false', TRIM_APPDEST=tmp / 'apps', TRIM_TEMP_LOGFILE='')
check('根目录场景退出码 0（不崩）', r.returncode == 0, r.stderr[:200])
check('根目录场景：假数据没被删', (pkgvar / 'db.sqlite3').exists())

print('\n=== D. uninstall_callback：删镜像，镜像名要解析成具体 tag ===')
tmp, pkgvar = new_tmp()
env, log = make_env(tmp)
compose_dir = tmp / 'apps' / 'docker'
compose_dir.mkdir(parents=True)
shutil.copy(ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'docker' / 'docker-compose.yaml',
            compose_dir / 'docker-compose.yaml')
r = run(CMD / 'uninstall_callback', env, TRIM_PKGVAR=pkgvar, wizard_delete_data='false',
        wizard_delete_image='true', TRIM_APPDEST=tmp / 'apps', TRIM_TEMP_LOGFILE='')
check('删镜像退出码 0', r.returncode == 0, r.stderr[:200])
called = log.read_text()
check('调用了 docker rmi', 'docker rmi ' in called, called[:300])
check('镜像名剥掉了 ${IMAGE_TAG:-…} 变量',
      f'docker rmi crpi-27a0zrsrqt4nsutn.cn-shanghai.personal.cr.aliyuncs.com/vita0519/tmp_preview:{VER}' in called,
      called[:400])
check('镜像名里没有残留的 ${ 或 }', '${' not in called.split('docker rmi')[-1].split('\n')[0])

# ==========================================================================
print('\n=== E. config_callback：端口非法 ===')
tmp, pkgvar = new_tmp()
env, log = make_env(tmp)
apps = tmp / 'apps'
(apps / 'docker').mkdir(parents=True)
shutil.copy(ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'docker' / 'docker-compose.yaml',
            apps / 'docker' / 'docker-compose.yaml')
tlog = tmp / 'user.log'
for bad in ('abc', '0', '70000', ''):
    tlog.write_text('', encoding='utf-8')
    r = run(CMD / 'config_callback', env, TRIM_PKGVAR=pkgvar, TP_SERVICE_PORT=bad,
            TRIM_APPDEST=apps, TRIM_TEMP_LOGFILE=tlog)
    msg = tlog.read_text(encoding='utf-8')
    check(f'端口「{bad or "空"}」被拒且退出码非 0', r.returncode != 0 and '没有生效' in msg,
          f'rc={r.returncode} msg={msg[:80]!r}')

print('\n=== F. config_callback：端口被别的程序占了 ===')
tlog.write_text('', encoding='utf-8')
env, log = make_env(tmp, busy_ports='8519')
r = run(CMD / 'config_callback', env, TRIM_PKGVAR=pkgvar, TP_SERVICE_PORT='8519',
        TRIM_APPDEST=apps, TRIM_TEMP_LOGFILE=tlog)
msg = tlog.read_text(encoding='utf-8')
check('占用时退出码非 0', r.returncode != 0, f'rc={r.returncode}')
check('占用时提示换端口', '8519' in msg and '占用' in msg, msg[:200])
check('占用时没有去 recreate', 'compose' not in log.read_text())

print('\n=== G. config_callback：正常改端口 ===')
tlog.write_text('', encoding='utf-8')
env, log = make_env(tmp, busy_ports='')
uicfg = apps / 'ui' / 'config'
uicfg.parent.mkdir(parents=True, exist_ok=True)
shutil.copy(ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'ui' / 'config', uicfg)
r = run(CMD / 'config_callback', env, TRIM_PKGVAR=pkgvar, TP_SERVICE_PORT='8519',
        TP_BIND_IP='[::]', TRIM_APPDEST=apps, TRIM_TEMP_LOGFILE=tlog)
called = log.read_text()
check('正常改端口退出码 0', r.returncode == 0, r.stderr[:300])
check('用 -p tmp-preview 而不是另起一个 project', '-p tmp-preview' in called, called[:400])
check('执行了 --force-recreate', '--force-recreate' in called, called[:400])
check('先停了自己的容器', 'docker stop' in called, called[:400])
check('重建时 TP_BIND_IP 透传给 compose（用户选的 [::] 不被丢）',
      'compose-env TP_BIND_IP=[::]' in called, called[:400])
check('ui/config 的占位符换成了 8519', '"port": "8519"' in uicfg.read_text(encoding='utf-8'),
      uicfg.read_text(encoding='utf-8')[:200])
check('提示语不再说「重启一次就刷新」', '重启一次本应用即可刷新' not in tlog.read_text(encoding='utf-8'))

# 老用户升级后没有 TP_BIND_IP 字段时，compose 变量回落 0.0.0.0（IPv6 默认关），
# 且脚本本身不依赖该变量就能完成重建
print('\n=== G2. config_callback：不带 TP_BIND_IP（老用户升级） ===')
tlog.write_text('', encoding='utf-8')
env, log = make_env(tmp, busy_ports='')
r = run(CMD / 'config_callback', env, TRIM_PKGVAR=pkgvar, TP_SERVICE_PORT='8519',
        TRIM_APPDEST=apps, TRIM_TEMP_LOGFILE=tlog)
called = log.read_text()
check('无 TP_BIND_IP 也能正常重建', r.returncode == 0, r.stderr[:300])
check('compose 环境里 TP_BIND_IP 未设置（由 compose 回落 0.0.0.0）',
      'compose-env TP_BIND_IP=<unset>' in called, called[:400])
cc_txt = (ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'docker' / 'docker-compose.yaml').read_text(encoding='utf-8')
check('compose 对 TP_BIND_IP 的回落值是 0.0.0.0（仅 IPv4）',
      '${TP_BIND_IP:-0.0.0.0}' in cc_txt)

print('\n=== H. install_callback：端口占位符回写 ===')
tmp2 = Path(tempfile.mkdtemp(prefix='fnos-p0b-'))
env, log = make_env(tmp2)
apps2 = tmp2 / 'apps'
(apps2 / 'ui').mkdir(parents=True)
shutil.copy(ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'ui' / 'config', apps2 / 'ui' / 'config')
r = run(CMD / 'install_callback', env, TRIM_APPDEST=apps2, TP_SERVICE_PORT='9123',
        TRIM_TEMP_LOGFILE=tmp2 / 'user.log')
check('install_callback 退出码 0', r.returncode == 0, r.stderr[:200])
txt = (apps2 / 'ui' / 'config').read_text(encoding='utf-8')
check('回写成实际端口 9123', '"port": "9123"' in txt, txt[:200])
check('没有留下 .p0tmp 临时文件', not list((apps2 / 'ui').glob('*.p0tmp')))

# ==========================================================================
print(f'\n{"=" * 46}')
if fail:
    print(f'失败 {len(fail)} 项 / 通过 {ok} 项')
    for x in fail:
        print(f'  - {x}')
    sys.exit(1)
print(f'全部通过：{ok} 项')

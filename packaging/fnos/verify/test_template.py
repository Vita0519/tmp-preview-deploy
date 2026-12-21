#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验 fpk 模板的 P0 改动（端口可配置 + 卸载选项 + 生命周期脚本）。

跑法：py tmp_shots/test_fnos_p0.py
全部通过退出码 0；任何一项失败退出码 1。

为什么要这些断言：
- fnOS 的 wizard 解析器是 Go 的，`initValue` 必须**字符串**。写成布尔值会让它
  拒绝解析整个包，用户看到的是误导性的 `19000: wizard required field not found`。
- wizard 字段名就是环境变量名，compose / ui/config / 脚本三处必须用同一个名字，
  写错一个就是「改了端口但图标不跟随」。
- bash 脚本在 Windows 上很容易被写成 CRLF，fnOS 上直接 `bad interpreter`。
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]  # verify -> fnos -> packaging -> 仓库根
TPL = ROOT / 'packaging' / 'fnos' / 'template'

ok = 0
fail = []


def check(name: str, cond: bool, detail: str = '') -> None:
    global ok
    if cond:
        ok += 1
        print(f'  [ok] {name}')
    else:
        fail.append(name)
        print(f'  [!!] {name}' + (f' — {detail}' if detail else ''))


def read(p: Path) -> str:
    return p.read_text(encoding='utf-8')


# --------------------------------------------------------------------------
print('\n=== 1. wizard JSON 结构与类型 ===')
WIZ = {}
for name in ('install', 'config', 'uninstall'):
    p = TPL / 'wizard' / name
    check(f'wizard/{name} 存在', p.exists())
    if not p.exists():
        continue
    raw = read(p)
    try:
        data = json.loads(raw)
        ok += 1
        print(f'  [ok] wizard/{name} 是合法 JSON')
    except Exception as exc:  # noqa: BLE001
        fail.append(f'wizard/{name} 非法 JSON')
        print(f'  [!!] wizard/{name} 非法 JSON — {exc}')
        continue
    WIZ[name] = data

    check(f'wizard/{name} 是数组且有 stepTitle', isinstance(data, list) and all('stepTitle' in s for s in data))
    bad_init, bad_opt, no_label = [], [], []
    fields = []
    for step in data:
        for it in step.get('items', []):
            t = it.get('type')
            if 'initValue' in it and not isinstance(it['initValue'], str):
                bad_init.append(f"{it.get('field')}={it['initValue']!r}")
            for o in it.get('options', []) or []:
                if not isinstance(o.get('value'), str):
                    bad_opt.append(f"{it.get('field')}.value={o.get('value')!r}")
                if 'label' not in o:
                    bad_opt.append(f"{it.get('field')}.option 缺 label")
            if t != 'tips':
                if 'field' not in it:
                    no_label.append(f'{t} 缺 field')
                if 'label' not in it:
                    no_label.append(f"{it.get('field')} 缺 label")
            if it.get('field'):
                fields.append(it['field'])
    check(f'wizard/{name} 的 initValue 全是字符串', not bad_init, '; '.join(bad_init))
    check(f'wizard/{name} 的 options.value 全是字符串且有 label', not bad_opt, '; '.join(bad_opt))
    check(f'wizard/{name} 的字段都有 field 与 label', not no_label, '; '.join(no_label))
    WIZ[name + '_fields'] = fields

check(
    'wizard/config 与 wizard/install 的端口字段同名',
    'TP_SERVICE_PORT' in WIZ.get('install_fields', []) and 'TP_SERVICE_PORT' in WIZ.get('config_fields', []),
    f"install={WIZ.get('install_fields')} config={WIZ.get('config_fields')}",
)
check(
    'wizard/uninstall 用的是标准字段 wizard_delete_data',
    'wizard_delete_data' in WIZ.get('uninstall_fields', []),
    str(WIZ.get('uninstall_fields')),
)

# radio 的「删除」值必须是字符串 "true"，脚本里按 = "true" 判断
un = WIZ.get('uninstall', [])
del_vals = []
for step in un:
    for it in step.get('items', []):
        if it.get('field') == 'wizard_delete_data':
            del_vals = [o.get('value') for o in it.get('options', [])]
check('wizard_delete_data 的选项值是 "true"/"false"', set(del_vals) == {'true', 'false'}, str(del_vals))

# --------------------------------------------------------------------------
print('\n=== 2. 端口变量贯通 ===')
manifest = read(TPL / 'manifest')
check('manifest service_port = 519', re.search(r'^service_port\s*=\s*519\s*$', manifest, re.M) is not None)
check('manifest checkport = false', re.search(r'^checkport\s*=\s*false\s*$', manifest, re.M) is not None)

compose = read(TPL / 'app' / 'docker' / 'docker-compose.yaml')
check('compose 端口映射带 TP_BIND_IP 且默认 0.0.0.0（只绑 IPv4）',
      '"${TP_BIND_IP:-0.0.0.0}:${TP_SERVICE_PORT:-519}:8000"' in compose, compose[:0])
check('compose 不再出现硬编码 519:8000', '"519:8000"' not in compose)
check('compose 不写死 host_ip、默认不监听 IPv6（不能出现 [::] 字面量）',
      '[::]:' not in compose.split('ports:')[1].split('environment:')[0], compose[:0])

# 监听地址选项：默认 0.0.0.0，[::] 必须由用户主动选，且文案要带风险提示
for name in ('install', 'config'):
    bind_items = [it for step in WIZ.get(name, []) for it in step.get('items', [])
                  if it.get('field') == 'TP_BIND_IP']
    check(f'wizard/{name} 有 TP_BIND_IP 字段', len(bind_items) == 1, str(bind_items))
    if bind_items:
        bi = bind_items[0]
        vals = [o.get('value') for o in bi.get('options', [])]
        labels = ' '.join(o.get('label', '') for o in bi.get('options', []))
        check(f'wizard/{name} 的 TP_BIND_IP 默认 "0.0.0.0"（IPv6 默认关）',
              bi.get('initValue') == '0.0.0.0' and bi.get('type') == 'radio', str(bi.get('initValue')))
        check(f'wizard/{name} 的 TP_BIND_IP 选项含 0.0.0.0 与 [::]',
              set(vals) == {'0.0.0.0', '[::]'}, str(vals))
        check(f'wizard/{name} 的 TP_BIND_IP 文案有 IPv6 风险提示',
              '高风险' in labels and '公网' in labels and '默认' in labels, labels[:120])
check('compose 复用内置 bridge、不新建自定义网络',
      re.search(r'^\s*network_mode:\s*bridge\s*$', compose, re.M) is not None
      and re.search(r'^\s*networks:\s*$', compose, re.M) is None,
      compose[:0])

uicfg = read(TPL / 'app' / 'ui' / 'config')
ui = json.loads(uicfg)
url = ui['.url']['top.allfather.preview.App']
check('ui/config 的 port 引用 TP_SERVICE_PORT', url.get('port') == '${TP_SERVICE_PORT}', str(url.get('port')))
check('ui/config 的入口 key 与 desktop_applaunchname 一致',
      'top.allfather.preview.App' in ui['.url'] and
      re.search(r'^desktop_applaunchname\s*=\s*top\.allfather\.preview\.App\s*$', manifest, re.M) is not None)

# 脚本里读的端口变量名必须一致
for f in ('install_init', 'install_callback', 'config_callback'):
    s = read(TPL / 'cmd' / f)
    check(f'{f} 读 TP_SERVICE_PORT', 'TP_SERVICE_PORT' in s)
check('install_init 记录监听地址且默认回落 0.0.0.0',
      '${TP_BIND_IP:-0.0.0.0}' in read(TPL / 'cmd' / 'install_init'))

# --------------------------------------------------------------------------
print('\n=== 3. 卸载逻辑 ===')
uc = read(TPL / 'cmd' / 'uninstall_callback')
check('uninstall_callback 判断 wizard_delete_data = "true"', '"${wizard_delete_data}" = "true"' in uc)
check('uninstall_callback 判断 wizard_delete_image = "true"', '"${wizard_delete_image}" = "true"' in uc)
check('uninstall_callback 有 TRIM_PKGVAR 空值/根目录保护', "'/' | '/var' | '/vol' | '/mnt'" in uc)
check('uninstall_callback 用 ${TRIM_PKGVAR:?} 兜底', '${TRIM_PKGVAR:?}' in uc)
check('uninstall_callback 日志里点明会删自动备份', '自动备份' in uc)

# --------------------------------------------------------------------------
print('\n=== 4. 脚本语法与换行 ===')
BASH = shutil.which('bash')
for f in sorted((TPL / 'cmd').iterdir()):
    if not f.is_file():
        continue
    data = f.read_bytes()
    check(f'cmd/{f.name} 是 LF 换行', b'\r\n' not in data)
    if BASH:
        r = subprocess.run([BASH, '-n', str(f)], capture_output=True, text=True)
        check(f'cmd/{f.name} bash -n 通过', r.returncode == 0, r.stderr.strip()[:200])

# --------------------------------------------------------------------------
print('\n=== 5. 配置 / 权限 ===')
priv = json.loads(read(TPL / 'config' / 'privilege'))
check('privilege 仍是 run-as=package', priv.get('defaults', {}).get('run-as') == 'package')
check('privilege 加了 docker 组', 'docker' in priv.get('defaults', {}).get('join-groups', []))
check('privilege 声明了 username', priv.get('username') == 'docker-tmp-preview')

res = json.loads(read(TPL / 'config' / 'resource'))
check('resource 的 docker-project 名是 tmp-preview',
      res.get('docker-project', {}).get('projects', [{}])[0].get('name') == 'tmp-preview')
cc = read(TPL / 'cmd' / 'config_callback')
check('config_callback 用同一个 project 名重建', 'PROJECT="tmp-preview"' in cc)
check('config_callback 会 force-recreate', '--force-recreate' in cc)

# --------------------------------------------------------------------------
print('\n=== 6. 前端提示 ===')
st = read(ROOT / 'frontend' / 'src' / 'views' / 'Settings.vue')
check('设置页提示「卸载会删自动备份」', '卸载应用时如果选了「删除用户数据」' in st)

# --------------------------------------------------------------------------
print(f'\n{"=" * 46}')
if fail:
    print(f'失败 {len(fail)} 项 / 通过 {ok} 项')
    for x in fail:
        print(f'  - {x}')
    sys.exit(1)
print(f'全部通过：{ok} 项')

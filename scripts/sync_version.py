"""改版本号只改仓库根 VERSION，然后跑这个脚本同步到各处的硬编码。

用法：python scripts/sync_version.py
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


CLI = ROOT / 'skills' / 'tmp-preview-agent' / 'scripts' / 'agentctl.py'
VERSION_LINE = re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M)

# fpk compose 的镜像行有两种写法，都要能改：
#   image: crpi-xxx.…/vita0519/tmp_preview:${IMAGE_TAG:-3.4.2}
#   image: crpi-xxx.…/vita0519/tmp_preview:3.4.2
FPK_IMAGE_VAR = re.compile(r'(image: \S*/tmp_preview:)\$\{IMAGE_TAG:-[\d.]+\}')
FPK_IMAGE_PIN = re.compile(r'(image: \S*/tmp_preview:)\d[\d.]*(?=[ \t]*$)', re.M)


def main() -> int:
    ver = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', ver):
        print(f'VERSION 内容不合法: {ver!r}', file=sys.stderr)
        return 1

    # 先把「可能找不到的东西」全验一遍再动手写，免得改了一半才退出、
    # 留下一堆半同步的文件让人自己收拾
    ctl = CLI.read_text(encoding='utf-8')
    if len(VERSION_LINE.findall(ctl)) != 1:
        print(f'{CLI.relative_to(ROOT)} 里没找到唯一的 `VERSION = "x.y.z"` 行，'
              f'版本号没同步：检查是不是被改过格式', file=sys.stderr)
        return 1

    # 前端 package.json
    pkg = ROOT / 'frontend' / 'package.json'
    data = json.loads(pkg.read_text(encoding='utf-8'))
    data['version'] = ver
    pkg.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    # 飞牛 manifest
    mani = ROOT / 'packaging' / 'fnos' / 'template' / 'manifest'
    text = mani.read_text(encoding='utf-8')
    text = re.sub(r'^version\s*=.*$', f'version               = {ver}', text, flags=re.M)
    mani.write_text(text, encoding='utf-8')

    # fpk compose 的镜像 tag：现在指向阿里云 ACR（国内直连 GHCR 拉不动）。
    # 这里必须数替换次数：以前的正则只匹「:数字」，某次被改成 ${IMAGE_TAG:-latest}
    # 之后就再没匹配上过，版本号静默不同步，直到有人翻包才发现。
    comp = ROOT / 'packaging' / 'fnos' / 'template' / 'app' / 'docker' / 'docker-compose.yaml'
    ctext = comp.read_text(encoding='utf-8')
    ctext, hits = FPK_IMAGE_VAR.subn(rf'\g<1>${{IMAGE_TAG:-{ver}}}', ctext)
    if not hits:
        ctext, hits = FPK_IMAGE_PIN.subn(rf'\g<1>{ver}', ctext)
    if hits != 1:
        print(f'{comp.relative_to(ROOT)} 的 image 行没按预期匹配（命中 {hits} 次，应为 1），'
              f'版本号没同步：检查这一行是不是被改过格式', file=sys.stderr)
        return 1
    if 'cr.aliyuncs.com' not in ctext:
        print('[!] 注意：fpk compose 的镜像不再指向阿里云 ACR，国内装机会拉不动', file=sys.stderr)
    comp.write_text(ctext, encoding='utf-8')

    # 根 compose 的镜像 tag：默认值仍是具体版本时才跟着走；
    # 已经改成 ${IMAGE_TAG:-latest}（跟最新）就保持不动，交给 .env 决定
    rcomp = ROOT / 'docker-compose.yml'
    rtext = rcomp.read_text(encoding='utf-8')
    rtext = re.sub(r'(image: ghcr\.io/vita0519/tmp-preview:)\$\{IMAGE_TAG:-[\d.]+\}',
                   rf'\g<1>${{IMAGE_TAG:-{ver}}}', rtext)
    rcomp.write_text(rtext, encoding='utf-8')

    # .env.example 的默认镜像版本：同样是 latest 就不动
    env = ROOT / '.env.example'
    etext = env.read_text(encoding='utf-8')
    etext = re.sub(r'^IMAGE_TAG=(?!latest\s*$).*$', f'IMAGE_TAG={ver}', etext, flags=re.M)
    env.write_text(etext, encoding='utf-8')

    # CI 默认 tag
    wf = ROOT / '.github' / 'workflows' / 'docker-image.yml'
    wtext = wf.read_text(encoding='utf-8')
    wtext = re.sub(r'default: "\d+\.\d+\.\d+"', f'default: "{ver}"', wtext)
    wtext = re.sub(r"inputs\.tag \|\| '\d+\.\d+\.\d+'", f"inputs.tag || '{ver}'", wtext)
    wf.write_text(wtext, encoding='utf-8')

    # 技能包自带的 CLI：`agentctl --version` 读的是这个常量，长期靠发版时手改，
    # 漏一次就会出现「CLI 报 3.1.1、站点是 3.1.2」这种对不上的情况（开头已验过能匹配）
    CLI.write_text(VERSION_LINE.sub(f'VERSION = "{ver}"', ctl, count=1), encoding='utf-8')

    print(f'已同步版本 {ver}：package.json / manifest / compose x2 / workflow / agentctl.py')
    return 0


if __name__ == '__main__':
    sys.exit(main())

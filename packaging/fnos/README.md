# 飞牛 fnOS 应用包（fpk）

把 tmp-preview 打成飞牛应用中心可安装的 `.fpk`。安装后由应用中心执行
`app/docker/docker-compose.yaml` 启停容器，数据落在应用数据目录。

## 目录

```
packaging/fnos/
├── template/                 # fpk 工程模板
│   ├── manifest              # 应用元信息（appname / version / service_port …）
│   ├── config/privilege      # 运行身份
│   ├── config/resource       # 声明 docker-project 与数据共享目录
│   ├── cmd/                  # 生命周期脚本（start/stop/status 等）
│   ├── wizard/install        # 安装向导（管理员账号、服务端口）
│   ├── wizard/config         # 应用设置里的「运行设置」（随时改端口）
│   ├── wizard/uninstall      # 卸载向导（数据 / 镜像留不留）
│   ├── app/docker/           # compose + 单阶段 Dockerfile
│   ├── app/ui/               # 桌面入口与图标
│   ├── ICON.PNG              # 64×64
│   └── ICON_256.PNG          # 256×256
├── verify/                   # 模板自检（静态 + 行为）
├── make_icons.py             # 从 frontend/public/icon-512.png 生成图标
├── build.py                  # 复制模板 + 打包源码 + fnpack build
└── out/                      # 产物（不入库）
```

## 模板自检

改完 `template/` 先跑这两个再打包，都不需要真机：

```bash
py packaging/fnos/verify/test_template.py    # 静态：wizard JSON、initValue 类型、端口变量贯通、bash -n
py packaging/fnos/verify/test_lifecycle.py   # 行为：假 docker + 假 ss 跑卸载删数据与改端口重建
```

`initValue` 必须是**字符串**：写成布尔值会让 fnOS 拒绝解析整个包，用户看到的是
跟类型毫无关系的 `19000: wizard required field not found`。

## 构建

> **发版前先改 `template/manifest` 的 `changelog` 行**：飞牛应用中心展示的「更新说明」读的就是这个字段。
> `scripts/sync_version.py` 只改 `version`，不会碰它——3.7.1～3.7.4 连发了四个版本，changelog 一直停在 3.7.0 的 Umami 那条。
> 顺手在 `scripts/release_xxx.py` 发版前 grep 一下这一行，确认写的是本版内容。

```bash
# 1. 前端产物（容器内不再装 Node，直接复制 dist）
cd frontend && npm run build && cd ..

# 2. 图标（改了站点图标才需要）
python packaging/fnos/make_icons.py

# 3. 打包（需要飞牛官方 fnpack）
#    https://developer.fnnas.com/docs/cli/fnpack/
python packaging/fnos/build.py
```

`fnpack` 不在 PATH 时用环境变量指定：

```bash
FNPACK=/path/to/fnpack python packaging/fnos/build.py
```

产物：`packaging/fnos/out/tmp-preview.fpk`

## 安装

镜像由 GitHub Actions 构建，同时推到 GHCR 与阿里云 ACR；**fpk 里的 compose 默认走 ACR**
（`crpi-27a0zrsrqt4nsutn.cn-shanghai.personal.cr.aliyuncs.com/vita0519/tmp_preview:<版本>`），
国内 NAS 直接拉得动。tag 与安装包版本一一对应，拉哪一版由 `manifest` 的 `version` 决定。

**先确认 NAS 能拉到镜像：**

```bash
# ACR（默认）
docker pull crpi-27a0zrsrqt4nsutn.cn-shanghai.personal.cr.aliyuncs.com/vita0519/tmp_preview:<版本>
# 或 GHCR 备源
docker pull ghcr.io/vita0519/tmp-preview:<版本>
```

- 提示 `denied`：私有仓库的包默认私有，去
  `https://github.com/users/Vita0519/packages/container/tmp-preview/settings`
  改成 Public；或在 NAS 上 `docker login ghcr.io -u Vita0519` 后再拉
- 提示超时：用包内源码本地构建（产物同名，compose 直接可用）

```bash
mkdir -p ~/tmpbuild && cd ~/tmpbuild
tar -xzf /path/to/tmp-preview.fpk
tar -xzf app.tgz
bash docker/build_image.sh     # 镜像名直接读 docker-compose.yaml，不用手改
```

然后：

1. 飞牛「应用中心 → 手动安装」，选择 `tmp-preview.fpk`
2. 向导里填管理员用户名、密码（至少 8 位）与服务端口（默认 519，被占用就换个空闲的）
3. 启动后访问 `http://<NAS 地址>:<端口>`

## 升级

应用中心上传新 fpk 即可，不需要先卸载，数据目录保留，表结构迁移在容器启动时执行。

`cmd/upgrade_init` 做三件事：清掉 v2.9.2 之前的旧容器名、清掉 3.4.2 及以前的
watchtower 看门狗、预拉新镜像（`docker compose pull`，拉不动不阻断）。

> **待真机确认**：fnOS 是否在升级后自动 `recreate` 容器。若发现「升级成功但版本号没变」，
> `docker inspect tmp-preview-fnos --format '{{.Config.Image}}'` 看 tag 是不是旧的，
> 是就在应用中心停止再启动一次。

## 运行方式

- 网络：`network_mode: bridge` 复用 Docker 内置 bridge，不新建 project 专属 bridge 网段
  （飞牛应用审核要求复用 `trim-default` 或内置 `bridge`；本应用单容器，没有容器间通信需求）。
- 端口：宿主机端口由安装向导 / 「应用设置 → 运行设置」决定（字段 `TP_SERVICE_PORT`），
  默认 `519` → 容器 `8000`。**manifest 里的 `service_port` 仍是 519**：老用户升级后端口不变。
- 监听地址（`TP_BIND_IP`）：默认 `0.0.0.0`，**只绑 IPv4、不监听 IPv6**。Docker 端口映射不写
  `host_ip` 时会同时绑 `0.0.0.0` 和 `[::]`，NAS 有公网 IPv6 时 519 就直接暴露到公网（飞牛审核
  要求默认关闭公网 IPv6 监听）。需要 IPv6 时在安装向导 / 运行设置里主动选「同时监听 IPv6
  （高风险）」，值为 `[::]`，compose 渲染成 `[::]:519:8000`；选项文案里写明了暴露风险。
  真机自查：`ss -lntp | grep 519` 默认只应出现 `0.0.0.0:519`，`ss -lntp -6 | grep 519` 应为空。
- `checkport = false`：系统自带的端口检查只认 `service_port` 这个固定值，用户改成 8519
  之后它仍会去查 519，把「519 被占用」误报成安装失败。所以关掉它，改由
  `cmd/install_init`（安装时）与 `cmd/config_callback`（改端口时）自己用 `ss` 检测。
- 改端口：应用中心 → 应用设置 → 运行设置。保存后 `config_callback` 会停下容器、
  确认新端口空闲、以 `-p tmp-preview`（必须与应用中心同一个 project）force-recreate，
  再把 `app/ui/config` 里的占位符换成实际端口。
- 数据：`${TRIM_PKGVAR}/data`（SQLite + 项目文件 + zip + `backups/` 自动备份）。
- 卸载：由 `wizard/uninstall` 的 `wizard_delete_data` 决定留不留，**默认保留**。
  注意自动备份也在这个目录里，选「删除」会连备份一起清空（向导里已写明）。
  `wizard_delete_image` 决定是否 `docker rmi` 释放镜像。
- 镜像：compose 只引用不构建（ACR 版本号 tag，可用 `.env` 的 `IMAGE_TAG` 覆盖）；
  包内 `app/docker/src` 是完整的构建上下文，便于在本机或 NAS 上 `docker build`
- 权限：`config/privilege` 里 `run-as: package` + `join-groups: ["docker"]`。
  生命周期脚本要用 `docker` 命令，没这个组就全部 Permission denied；脚本里都做了
  `docker info` 自检，没权限会降级并在日志里说明，不阻断安装。

## 外网访问

推荐 Cloudflare Tunnel，并显式指定 HTTP/2（家宽 UDP 常被限速）：

```bash
cloudflared tunnel run --protocol http2 --token <TOKEN>
```

## 已知限制

- **从 HTTPS 门户（5667）点桌面图标可能白屏**：`app/ui/config` 用的是
  `protocol: http` + 固定端口，桌面前端会把访问地址拼成 `https://nas:<端口>/`，
  TLS 握手失败 + 混合内容拦截。从 HTTP 门户（5666）或直接用 `http://nas:<端口>` 正常。
  彻底解决要迁到飞牛统一网关（`gatewayPrefix` + unix socket），是独立一版的事。
- **改端口后桌面图标可能需要刷新**：桌面入口在安装期就写进了注册表，运行期不重读
  `app/ui/config`。`config_callback` 会把文件里的端口改成实际值，但注册表要等
  应用重启或重装才同步。数据不会丢。
- 首次安装需要 NAS 能拉取镜像（ACR 或 GHCR），拉不动可用包内 `build_image.sh` 本地构建
- 应用内目前是单租户；如需多租户共享一套实例，需要额外做租户改造

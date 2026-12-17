# 架构与设计取舍

## 组件

```
                    ┌──────────────────────────────┐
  浏览器 / agent ──▶│ FastAPI (uvicorn, 单进程)      │
                    │                              │
   /v/<slug>        │  pages.py   服务端渲染外壳     │
   /p/<slug>/*      │  routers/public.py  文件直出   │
   /download/<slug> │  routers/projects.py  增删改查 │
   /api/*           │  routers/auth|agents|settings │
   /                │  SPA（frontend/dist）         │
                    └───────┬──────────────┬───────┘
                            │              │
                    SQLite (WAL)     /data/projects/<slug>/
                    /data/db.sqlite3 /data/zips/<slug>.zip
```

单容器部署：前端在构建阶段由 Node 编成静态产物，运行时由 FastAPI 同端口托管，
不额外挂 Nginx（少一跳、少一个容器），反向代理交给宿主机的 Caddy/Nginx（可选）。

## 为什么这么选

| 决策 | 原因 |
|---|---|
| SQLite + WAL | 万级项目、单机、读多写少。WAL 让读不阻塞写，`BEGIN IMMEDIATE` 短事务即可；无需额外中间件 |
| 文件存磁盘而非 DB blob | 大文件（模型/视频）走 `FileResponse` 零拷贝，DB 只存元数据 |
| 访问计数内存累加 | 每次访问写盘会成为瓶颈。内存计数 + 3s 批量落库 + 日粒度 `daily_views`，掉电最多丢 3 秒计数 |
| 访客页服务端渲染 | 预览页要"秒开"，不加载 40KB+ 的 SPA；外壳 HTML 约 7KB，内联 CSS/JS |
| 单 worker | 计数缓冲与到期巡检是进程内任务。多 worker 需拆成外置计数（Redis）与独立 cron |
| API Key 而非 JWT | 机器调用场景，Key 可直接吊销、可轮换；浏览器端仍用 HttpOnly 会话 Cookie |

## 数据模型

```sql
users(id, username UNIQUE, display_name, role[admin|agent], password_hash,
      api_key UNIQUE, active, created_at, last_login_at)
sessions(token PK, user_id, created_at, expires_at, ua)
projects(id, slug UNIQUE, title, description, owner_id, kind[static|zip|link],
         entry, file_count, size_bytes, has_zip, zip_name, link_url,
         visibility[portal|link|private], allow_download, expire_action[block|delete],
         expires_at NULL=永久, status[active|expired|deleted], views, downloads,
         created_at, updated_at, last_viewed_at, legacy_source)
tags(id, name UNIQUE) / project_tags(project_id, tag_id)
daily_views(project_id, day, count)
events(id, at, user_id, action, project_id, detail)
settings(key, value)
```

索引覆盖：`owner_id`、`status`、`expires_at`、`views`、`updated_at`，列表页默认按 `updated_at DESC`。

## 权限模型

- **管理员**：全部项目的读写、成员管理、系统设置。
- **成员（agent）**：只能读写 `owner_id = 自己` 的项目；成员管理接口返回 403。
- **访客**：只看得到 `visibility != private` 的项目；`private` 仅归属者与管理员可访问
  （实现方式：`_public_state()` 里对 private 项目要求已登录且是 owner/admin）。
- 机器调用：`Authorization: Bearer <api_key>`；浏览器：`pv_sid` HttpOnly Cookie（默认 7 天）。

## 请求路径与缓存

| 路径 | 行为 |
|---|---|
| `GET /p/<slug>` | 静态项目 **302 → `/p/<slug>/`**（保留 query、`no-store`）；入口在子目录（单文件 `dir/x.html`）时 302 → `/p/<slug>/<entry>`。相对路径按 URL 目录解析，裸根地址不直接出页面；外链仍 302 到 `link_url` |
| `GET /p/<slug>/<path>` | 命中文件 → `FileResponse`；无扩展名 → 补 `index.html`（`/p/<slug>/about` 先 302 → `/p/<slug>/about/`）；仍无 → 回退项目 `entry`（SPA 兜底，不跳转）；路径越界 → 404 |
| 缓存头 | 入口文档 `no-store`；静态子资源 `public, max-age=300`；均带 `ETag`，命中 `If-None-Match` 返回 304 |
| 页面缓存头 | **分三档**：① 匿名且无查询参数的门户 = `public, max-age=0, s-maxage=60, stale-if-error=600`（浏览器仍然每次校验、靠 ETag 拿 304，只有共享缓存/CF 边缘挡 60 秒；`stale-if-error` 让源站宕机时边缘继续发旧页而不是 502）；② 登录态门户 = `private, max-age=0`（页面里有「新建项目」这类因人而异的按钮，边缘绝不许缓存）；③ 预览页 `/v/<slug>` 与带查询参数的筛选结果 = `no-cache`（预览页可能是私有项目的壳子，按 URL 缓存会泄露标题与存在性）。都没有 `no-store`：我们本来就不落盘，`no-store` 只会让中间层连校验都省掉 |
| 门户 ETag | 门户（仅「匿名 + 无查询参数」这一档，也就是走整页缓存的那一档）按**最终 HTML**算 `W/"<sha1 前 20 位>"`，`If-None-Match` 命中直接 304；登录态与筛选结果因人/因参数而异，不发 ETag。用 HTML 哈希而不是数据指纹，是因为指纹漏掉「打标签、标签改名、成员改显示名」这些不动 `projects.updated_at` 的改动，会出现「页面变了却回 304」。为了让哈希稳定，渲染用的时间戳按 5 分钟取整（卡片倒计时与进度条前端每秒自己重算） |
| HEAD | 页面类路径（`/`、`/v/`、`/p/`、`/site.webmanifest`、`/api/health` 等）同时接受 `GET` 与 `HEAD`，HEAD 只回头不回体、`Content-Length` 与 GET 一致，且不计入访问量。`/{full_path:path}` 兜底路由故意**不**接 HEAD，否则 `HEAD /api/xxx` 会被兜成「200 + index.html」 |
| 计数 | 只有「入口文档 + `Accept: text/html` + GET」才 +1，子资源、SPA 内部跳转与 HEAD 都不重复计 |
| `GET /download/<slug>` | 有预置 zip 直接发；没有则按需打包（`ZIP_DEFLATED`，保留 mtime）并缓存到 `/data/zips`；项目失效则 302 回门户 |
| `GET /v/<slug>` | 可见且未到期 → 预览外壳；外链 → 302 到 `link_url`；失效/无权/无入口 → 302 `/?gone=1` |
| `GET /v/<slug>/` | **302 → `/v/<slug>`**（保留 query、`no-store`）；带斜杠的带壳地址归一到无斜杠规范地址，否则会落到 SPA 兜底成控制台 |

## 到期处理

后台任务每 60s 扫一遍 `status='active' AND expires_at <= now`：

- `expire_action='block'` → 置 `status='expired'`，文件保留，访问 **302 回门户首页**（并带「链接已失效」提示）；
- `expire_action='delete'` → 删目录 + 删 zip + 删行（`project_tags`、`daily_views` 级联）。

`PATCH /api/projects/{slug}` 带 `revive: true` 可以把已到期项目重新激活。

## 上传流程

1. `multipart/form-data` 接收 `files[]`（保留相对路径）或单个 `zip`；请求体在中间件层按 `MAX_UPLOAD_MB + 2MB` 流式封顶，超了不读 body 直接 413；
2. 先把文件 / zip 写进 `.tmp-<slug>-xxxx` 暂存区，写入循环里逐块累计字节，超过 `MAX_UPLOAD_MB`（files 与 zip 合计）立刻中止 —— 绝不先替换正式目录再判大小；
3. 计算 `file_count` / `size_bytes` / `entry`，在同一个数据库事务里写元数据与标签；事务里才把暂存 `os.replace` 成正式目录 / zip，旧版先改名留着，`COMMIT` 成功后才删；任何一步失败都回滚并把旧版换回来；
4. 同名 slug 视为覆盖：保留 `views` 与 `created_at`，`updated_at` 刷新。

## 前端

Vue 3 + Vite，无 UI 框架，`styles.css` 是一套手写设计系统（暖灰画布 + 单强调色、
1px 描边分层、160–220ms 缓动）。强调色默认电光蓝 `#2563eb`，由设置页写进
`--brand*` 一组 token，全站（含门户页）跟着换。图标是一套 16px 栅格的线性图标
（`Icon.vue`，1.5 描边、圆头端点），标志是纯色平涂的直角沙漏（`BrandMark.vue`，
`frontend/public/favicon.svg` 为唯一矢量源，其余尺寸由 `tools/gen_icons.py` 生成）。
列表页的分面、筛选、排序全部走服务端，前端只维护筛选状态（写入 localStorage），
倒计时用 `server_now` 校准后本地每秒重算。

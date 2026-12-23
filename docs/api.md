# 接口一览

鉴权方式：

- 浏览器：`pv_sid` HttpOnly Cookie（`POST /api/auth/login` 下发，7 天）
- 机器调用：`Authorization: Bearer <api_key>` 或 `X-API-Key: <api_key>`

标记含义：🟢 公开 · 👤 需登录 · ✍ 需 `publisher` 及以上 · 🛡 仅管理员

角色三档：`viewer`（仅门户）/ `publisher`（可发布项目）/ `admin`（管理员）。老的 `agent` 角色在启动迁移时会自动转成 `publisher`。

## 认证

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/auth/login` | 🟢 | `{username, password}` → 设置 Cookie，返回 user |
| POST | `/api/auth/logout` | 👤 | 清会话 |
| GET | `/api/auth/me` | 👤 | 当前用户；仅当用 API Key 调用时才回显 api_key（浏览器会话不返回） |
| POST | `/api/auth/token` | 🟢 | `{username, password}` → 长期 API Key（CLI 用） |
| POST | `/api/auth/password` | 👤 | `{old_password, new_password}`。改完会踢掉该账号**其他设备**的会话，保留当前这台；返回 `revoked`（踢掉几条） |

## 项目

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/projects` | ✍ | 列表。参数：`q`、`agent`、`tag`(可重复)、`kind`、`status`(online/expired/permanent/all)、`visibility`、`collection`(分组 id / `none`)、`expiring_hours`、`sort`、`order`、`limit`、`offset`。返回 `items`、`total`、`stats`、`facets`、`server_now` |
| GET | `/api/projects/{slug}` | ✍ | 详情：含 `files[]`、`daily_views[]`、`events[]` |
| POST | `/api/projects` | ✍ | 上传（multipart）：`slug,title,description,tags,hours,forever,expire_action,allow_download,visibility,collection,files[],zip,owner(管理员)`。`hours` 省略时按可见性取默认时长；`allow_download` **默认为关**（静态站默认只预览，传 `1` 才开放）；zip 包项目上传时自动置为开放；外链项目恒为关；`collection` 是分组 id 或 `none`（显式移出/不归类）；**不传或留空**时走「默认分组」规则（见分组章节）。**超出 `MAX_UPLOAD_MB` → 413**：请求体在接收阶段就被流式封顶，写盘逐块累计；失败只清暂存，已有项目的文件与记录原样保留（覆盖更新失败不丢旧版） |
| POST | `/api/projects/link` | ✍ | 登记外链：`{link_url,title,slug,description,tags,hours,forever,visibility,collection_id}`；不传 `collection/collection_id` 同样走「默认分组」规则，显式 `none` / `0` 保持未归类 |
| PATCH | `/api/projects/{slug}` | ✍ | 改属性：`title,description,tags[],visibility,allow_download,expire_action,hours,permanent,expires_at,slug(改名),revive,collection_id`（`null` / `"none"` = 移出分组）。`allow_download` 只对静态站生效，外链传了也忽略 |
| DELETE | `/api/projects/{slug}` | ✍ | 删除项目与文件 |
| POST | `/api/projects/bulk` | ✍ | `{slugs[], action}`，action ∈ `delete, expire, permanent, extend, allow_download, deny_download, visibility, tag_add, collection, recommend, unrecommend`（`collection` 带 `collection_id`，`null` = 移出；`recommend`/`unrecommend` 仅 admin，否则 403） |
| GET | `/api/projects/download.zip` | ✍ | **打包下载**：`slugs=a,b,c`（≤200）或 `scope=all` + 列表同款筛选（`q,agent,tag,kind,status,visibility,collection,expiring_hours`）。每个项目一个文件夹 `<账号>/<slug>/`，根上带 `manifest.json` 与 `README.txt`；外链项目不进包，只记在 manifest 的 `links` 里。按「能编辑就能拿走」判权限，**不看**项目级 `allow_download`；不写访客下载计数 |
| POST | `/api/projects/{slug}/reset-views` | ✍ | 访问计数清零 |
| GET | `/api/stats/trend` | ✍ | 近 N 天访问趋势（默认 14） |

**重名规则**：同一个成员名下不允许出现两个同名项目（比较时忽略大小写与首尾空格）。
新建、登记外链、改名三条路径都会校验，撞上就返回 `409`，`detail` 里会点名占用的那个 slug：

```json
{"detail": "项目名「落地页 v3」已被你的其它项目占用（landing-v3）。换个名字，或者直接用那个 slug 覆盖更新。"}
```

- **覆盖更新不算冲突**：上传时用已有的 `slug` 再传一次，标题不变也照样成功；
- **跨成员不算冲突**：两个人各有一个「落地页 v3」互不影响（彼此看不到）；
- 管理员 `owner=` 替某人建项目时，按**那个成员**的命名空间判重；
- 历史上已经重名的老数据不会被自动改名，只在新建/改名时拦截。

**长度规则**：按**显示宽度**数，不是字符个数——中文算 `1`、半角（英文字母/数字/空格/标点）算 `0.5`，
上限 `10`，也就是 **10 个中文字符 ≈ 20 个英文字符**。规则由 `/api/meta` 的 `title_rule` 下发：

```json
{"max_width": 10, "max_cjk": 10, "max_narrow": 20, "hint": "最多 10 个中文字符（约 20 个英文字符）"}
```

两条路走法不同，故意的：

| 场景 | 超长时 | 为什么 |
|---|---|---|
| `PATCH /api/projects/{slug}` 改名 | **422**，`detail` 写明当前宽度 | 名字是用户刚敲的，偷偷改掉更讨厌 |
| 上传 / 登记外链时传的 `title` | **自动截断**到上限内，响应里给真实落库的名字 | 为了一个名字把人拦在上传门外不值当 |

```json
{"detail": "项目名最多 10 个中文字符（约 20 个英文字符），当前 11 个"}
```

截断不会劈坏字符，也会去掉尾部的空格与标点；不传 `title` 时从文件名 / URL 推导，同样按这条规则截。

## 分组（项目层级归类）

两级：**分组 → 子分组**，项目挂在任意一层（挂在父分组上的不会自动算进子分组）。
表里只有 `parent_id`，没有写死 `level`，以后要放开深度不用迁表。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/collections` | ✍ | 树：`{items:[{id,name,parent_id,owner_id,owner,owner_display,icon,sort,count,count_own,count_foreign,total,total_foreign,children}], owners, unassigned, total, visibility:{portal,link,private}, max_depth}` |
| POST | `/api/collections` | ✍ | 新建：`{name, parent_id?, icon?}`。同名（同层）→ 409；挂到子分组下（第三层）→ 422 |
| PATCH | `/api/collections/{id}` | ✍ | 改名 / 换图标 / 调顺序 / 移动：`{name?,icon?,sort?,parent_id?}` |
| DELETE | `/api/collections/{id}` | ✍ | 删分组。默认**只删壳**，里面的项目退回「未归类」；`?with_projects=1` 才连项目与文件一起删。若删的是主人最后一个根分组、且主人名下仍有未删除项目，同事务自动补回「默认分组」并收编未归类项目（保证「有项目就有分组」） |

返回字段里 `count` 是直属项目数，`total` 是含子分组的合计；`total`（顶层）已经包含「未归类」，
所以侧栏的「全部项目」跟项目列表的 `total` 永远对得上。非管理员只统计**自己名下**的项目。
`visibility` 是三档可见性的数量（`portal/link/private`，三者之和 = `total`），
控制台侧栏把它们当成常驻分类，所以工具栏里的可见性下拉只在窄屏兜底时才出现。

### 归属（管理员视角）

每个节点带上创建者：`owner_id` / `owner`（账号）/ `owner_display`（显示名）。
计数按**看的人**拆成两半：`count_own` / `count_foreign` 是直属的「我的 / 别人的」，
`total_foreign` 是含子分组滚上来的别人的项目数；侧栏在数字后面补一个 `+N` 就表示这个。

管理员额外拿到一份 `owners` 汇总，按「自己排第一 → 项目多的靠前」排序：

```json
{"owners": [{"id": 1, "username": "admin", "display_name": "管理员", "count": 3, "total": 39, "total_foreign": 1},
            {"id": 7, "username": "alice", "display_name": "Alice", "count": 1, "total": 2, "total_foreign": 0}]}
```

`count` 是根分组个数、`total` 是这些分组里的项目数（含子分组）。普通成员这个字段是 `[]`——
他本来就只看得见自己的分组，再分组纯属噪音。

侧栏据此按成员分组、并给一个成员筛选下拉；**筛掉一个人不会改变 `/api/projects` 的查询范围**，
它只是把侧栏这几根枝收起来（工具栏那个「可见性」是组内快筛，两者都不换范围）。

删分组的返回：

```json
{"ok": true, "removed": 2, "moved_to_unassigned": 1, "deleted_projects": 0, "name": "办公"}
```

`removed` 是删掉的分组个数（含子分组），两个数字只会有一个非零。

### 成员默认分组（`默认分组`）

- **建成员不预建空分组**：没有项目的成员不会出现在 `owners` / 侧栏按成员分段里；
- **有项目就有分组**：成员上传项目 / 登记外链时，若没指定分组（`collection` 不传或留空）：
  1. 名下已有名为「默认分组」的根分组 → 新项目归进去；
  2. 名下没有任何根分组 → 自动建「默认分组」（根分组）并把名下所有未删除（含 `expired`）未归类项目收编进去；
  3. 名下已有别的根分组 → 不动，项目仍留在「未归类」（不替整理好分组的人乱挪）。
  显式 `collection=none`（或 `"0"` / `"unassigned"`）永远表示不归类，不触发默认分组；
- **项目归属独立于状态**：归组/收编以 `status<>'deleted'` 为准（`expired` 也进组）；侧栏分组计数沿用在线口径（`status='active'`），所以组内切「全部状态」看到的是组里含已到期的全部项目，数字比侧栏徽标大属正常；
- **删最后一个根分组**后只要主人还有未删除项目，删除事务里会自动补一个新的「默认分组」收编；
- **存量回填**：升级启动（或恢复老备份）时 `init_db()` 按上面同一口径给已有未归类项目的成员补一次「默认分组」，
  完成后写 `settings.member_default_group_v1=1`；之后用户删掉默认分组，重启/恢复不会再自动长出来。
  老备份恢复到新版本会看到原本散落的项目被收进各成员的「默认分组」；新备份恢复回旧版本则只是普通分组记录，旧代码忽略未知 setting 键，无破坏。
- **3.7.7 补丁（`member_default_group_v2`）**：v3.7.7 的 v1 回填只收编了 `active`，已到期项目漏在「未归类」；升级到修复版启动时，`init_db()` 会把已有「默认分组」名下仍挂在「未归类」的 `expired` 项目补收进去（不动 `active` 的未归类，避免误收显式移出的项目），并给只有到期项目的无根分组成员补建「默认分组」；同样只跑一次。

**筛选**：`GET /api/projects?collection=12` 取 12 及其子分组的项目；`collection=none` 只取未归类的；
非数字且不是 `none` → `400`（以前会静默当成「全部」，看着像筛了其实没筛）。

## 导入 / 导出（浏览器书签）

Chrome、Edge、Firefox、Safari 导出的书签都是同一种 Netscape HTML，一个解析器全吃。
**文件夹 → 分组，书签 → 外链项目**（默认 `visibility=private`，仅自己可见）。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/import/bookmarks` | ✍ | multipart：`file`（或 `text` 直接贴 HTML）、`parent_id`、`visibility`、`tag`、`dry_run` |
| GET | `/api/export/bookmarks` | ✍ | Netscape HTML 附件；`?collection=<id>` 只导这个分组（含子分组） |

导入的层级映射：

| 场景 | 结果 |
|---|---|
| 不指定 `parent_id` | 书签一级文件夹 → 一级分组；二级 → 子分组；**更深的层折进第二级** |
| 指定 `parent_id` | 目标分组已经是一级，只能再往下放一层：书签一级文件夹 → 它的子分组，更深折进去 |

其它规则：

- 同一个网址**重复导入自动跳过**（按 `link_url` 判重，跨次也有效），所以反复导同一个文件不会长出一堆重复项目；
- `javascript:` / `place:` / `data:` / `chrome:` / `about:` / `file:` 这类地址直接丢弃；
- 书名超长会按项目名规则截短并加 `(2)` / `(3)` 去重；
- 单文件 8MB 上限，一次最多 500 条，超出的部分在 `truncated` 里报数。

```json
{"ok": true, "dry_run": false, "created": 5, "folders_created": 3, "parsed": 6,
 "skipped_duplicate": 0, "skipped_invalid": 1, "truncated": 0, "visibility": "private"}
```

`dry_run=1` 时只解析不落库，额外返回 `folders`（`[[一级, 二级], …]`）、`items`（最多 200 条预览）与 `will_create`。
导出的响应带 `X-Bookmark-Count`，方便脚本核对条数。

## 备份 / 恢复（仅管理员）

备份 = **一个 zip**：数据库在线快照（`sqlite3.backup()`，WAL 里没落盘的也会带上）+ `projects/` + `zips/` + `branding/` + `manifest.json`。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/backup` | 👑 | 直接下载 `preview-backup-<时间>.zip`；打完临时文件自动清掉 |
| POST | `/api/backup/inspect` | 👑 | 上传 zip，只读检查：`{db, files, zips, branding, manifest}`。不是本站备份 → 422 |
| POST | `/api/backup/restore` | 👑 | 用 zip 覆盖现网数据，返回 `{ok, counts, backup_dir, files, zips, migrated, migrate_error}` |

恢复是**整体换血**，但旧数据不会消失：现网的 `db.sqlite3`（连同 `-wal`/`-shm`）、`projects/`、`zips/`、`branding/` 会被整体挪进
`data/.backup-before-restore-<时间>/`，只保留最近 3 份。实在删不掉的会被改名丢进 `data/.trash/`，不会悄悄占满磁盘。

```json
{"ok": true, "counts": {"projects": 25, "users": 6, "collections": 3, "tags": 15},
 "backup_dir": ".../data/.backup-before-restore-20261102-083925", "files": 324, "zips": 3,
 "migrated": true, "migrate_error": null}
```

`counts.projects` 只数 `status='active'`，跟控制台列表的总数一致。

**老备份包兼容**：恢复前会先做结构体检——

- 只差「迁移能补」的列（`projects.collection_id`、`users.key_*`）→ 照常恢复，换完立刻 `init_db()` 补齐，
  `migrated` 为 `true`，**不需要重启**；
- 连 `kind` / `status` 这类核心列都没有（比上一个版本还老）→ **422 拒绝**并列出缺哪些字段，
  此时现网数据**一个字节都没动**；
- 迁移本身失败时 `migrated=false` + `migrate_error` 给出原因，数据已经换上了，
  但旧库还在 `.backup-before-restore-<时间>/` 里可以挪回来。

> 恢复会连 `sessions` 表一起换，**所有登录状态回到备份那一刻**——恢复后通常需要重新登录。

## 成员

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/agents` | 🛡 | 成员列表（含项目数、在线数、访问数、Key 末 6 位）。查询参数：`q`（账号/显示名/绑定 Agent 模糊搜）、`role`、`status`（`active`/`disabled`）、`sort`（`created_at`/`last_login_at`/`key_used`/`views`/`projects`/`online`/`username`）、`order`（`desc`/`asc`）、`limit`、`offset`。`limit=0`（默认）返回全部；响应带 `total` |
| POST | `/api/agents` | 🛡 | 创建：`{username, display_name, password, role}` → 返回 password/api_key |
| PATCH | `/api/agents/{id}` | 🛡 | `{display_name, active, password, rotate_key, role}`。`role` ∈ `viewer/publisher/admin`，不能改自己，也不会让管理员数量归零。带 `password` 时该成员全部会话立即失效（重置自己时保留当前设备），响应多一个 `revoked` |
| DELETE | `/api/agents/{id}` | 🛡 | 删除成员及其全部项目 |
| GET | `/api/agents/{id}/key` | 🛡 | 查看完整 API Key |

## 设置

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/settings` | 🛡 | 站点配置 + `ttl_defaults` + `theme` + `site_icon` + `author` + `author_types` + `beian` + 运行信息 + 最近操作 |
| PATCH | `/api/settings` | 🛡 | `{site_title, ttl_defaults:{portal,link,private}, default_expire_action, public_portal, portal_max, portal_cols, theme_plugin, theme_accent, tag_max_per_project, tag_bar_limit, author, beian, umami}`；切 `theme_plugin` 时主色跟随该主题默认值（除非同请求带 `theme_accent`） |
| POST | `/api/settings/icon` | 🛡 | `multipart/form-data` 上传站点图标，字段名 `file`；同时间只留一份 |
| DELETE | `/api/settings/icon` | 🛡 | 删除自定义图标，回到内置沙漏图标 |
| POST | `/api/settings/beian/parse` | 🛡 | `{text}`：粘贴备案页「复制 HTML 代码」那段，返回 `{icp_no, psb_no, psb_code}`；认不出 → 422 |
| POST | `/api/settings/tags/prune` | 🛡 | 清理没有任何项目在用的标签，返回剩余占用 |

### 页脚备案信息（`beian`）

门户页脚最后一行，渲染在 `<footer class="pfoot">` **之后**（不挤占 AGPL 署名那一行）：

```json
{"icp_no":"粤ICP备2024306829号-1","icp_url":"https://beian.miit.gov.cn/",
 "psb_no":"粤公网安备44195002000102号","psb_code":"44195002000102",
 "badge":"builtin","links":[{"label":"隐私政策","url":"/privacy"}],"filled":true}
```

- 存 `settings` 里的一条 JSON（key = `beian`），**没有新表**，备份包结构不变；
- 只填号：ICP 链接固定工信部，公安号从号里提取数字拼 `beian.mps.gov.cn/#/query/webSearch?code=`；
- `psb_code` 由服务端算，前端不用传；`badge` 只认 `builtin` / `none`；
- 号码只允许中文、字母、数字、`-`、空格（`<` `>` `"` 等一律判无效并清洗成空串，不静默改号）；
- `links` 只放行 `http(s)://`、`/` 开头相对路径、`mailto:`，最多 5 条；
- 两个号都没填 → 门户不渲染这一行（连空容器都不留）；
- 恢复旧备份会把这条设置一起退回那次备份时的状态（整库覆盖的既有语义）。

### 访问统计（Umami 埋点）

可选，默认关闭。设置页「站点」面板末尾三行：开关 / 脚本地址 / Website ID。

```json
{"enabled": true, "active": true,
 "script": "https://umami.example.com/script.js",
 "website_id": "3f1b9c2e-8a44-4d17-9c55-2b6a1e0f7d33", "max_len": 500}
```

- `enabled` 是开关，`active` 才是「真的会注入」：开关开着但字段没填齐 → `active=false`；
- 关掉开关**不清空**两个字段，下次打开不用重填；
- PATCH 里不带 `enabled` 键时按旧语义处理（两个字段都填齐即视为开启），早先的前端不会突然失效；
- `script` 只收完整 `http(s)://` 地址或以 `/` 开头的站内路径（反向代理场景），
  **`//host/x.js` 这种协议相对写法一律拒绝**——看着像站内路径、实际会打外站；长度 ≤ `max_len`；
- `website_id` 只接受字母、数字、连字符，8–64 位；
- 不做「贴任意 script」：那等于在设置页开一个存储型 XSS 口子。注入时地址与 ID 都走 `json.dumps`，
  再把 `<` 转成 `\u003c`（`check()` 的白名单是第一道，这是第二道）；
- 注入点是**门户 / 预览页外壳 / 错误页**的 `</body>` 之前，方式是「`load` 之后动态插一个 async script」
  （实测静态 `defer` 会把 DOMContentLoaded 推迟一整个脚本加载时长，动态注入只差几毫秒）；
  **跳转页不注入**（0 秒 `location.replace`，来不及上报）；
- 用户上传的 HTML 原样输出，**不被改写**：统计到的是外壳的 PV / UV / 来源 / 设备，
  项目内部 iframe 里的翻页与停留时长统计不到；
- 脚本加载失败静默（`onerror` 空实现），Umami 挂了不影响访客；
- 存在 `settings` 表（key = `umami_enabled` / `umami_script` / `umami_id`），**没有新表**，备份包结构不变。

### 分享卡片（Open Graph）

门户 `/` 与预览外壳 `/v/<slug>` 的 `<head>` 里注入 7 条 `og:*`（外加 `name="description"` 与
`twitter:card`）。微信从手机浏览器分享时会按这些元信息生成卡片，其他 App 也认同一套。

| 字段 | 门户 | 预览外壳 |
|---|---|---|
| `og:title` | 站点名 | 项目名（不含站点名，`og:site_name` 已经带了） |
| `og:description` | 站点副标题 | 项目说明；没写就用「谁分享的 · 多大」，最长 110 字压成一行 |
| `og:url` | `{base}/` | `{base}/v/{slug}` |
| `og:site_name` | 站点名 | 站点名 |

- **`{base}` 由请求头推**：`X-Forwarded-Proto` → `X-Forwarded-Host` → `Host`。反代后面写对配置就自动正确。
- `og:image` 必须是**绝对地址**，优先级：项目自带的 `og-image.png|jpg|jpeg|webp` / `social.png`
  （`/p/{slug}/…`）→ 管理员上传的站点图标（`/site-icon`）→ 内置 `/og-card.jpg`（512×512 分享图）。
  微信要求图 ≥300×300，所以不用 180 的 `apple-touch-icon`。
- 只加在**我们自己渲染的页面**上，用户上传的 HTML 一个字不改；`kind=link` 项目 `/v/` 是 302，
  卡片用的是目标站自己的元信息。
- 门户整页缓存把 `{base}` 也算进指纹（2 秒盲缓存同样比对）：页面里有绝对地址，
  同一份 HTML 不能换个域名还复用。
- 微信**只在第一次抓取时缓存卡片**，改完标题/图得等它重抓，这是客户端行为，不是服务端缓存。

### 主题插件与商店（仅管理员）

主题 = `theme.json` **语义令牌清单**（声明式，无可执行代码），内置 `noir`（玄夜·深色，默认）与
`ivory`（象牙·浅色）；`--brand-*` 一族由 `theme_accent` 按主题明暗实时派生，不进清单。
格式与发布见 `examples/theme-plugin/README.md`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/settings/themes/index` | 主题索引（商店「精选/全部」的来源）。三级缓存：进程内 30 分钟 → `DATA_DIR/themes/index-cache.json` → 内置精选；返回 `{items, source: network\|cache\|builtin, error, count}`，**取不到也不报错**，只降级 |
| GET | `/api/settings/themes/preview-image` | `?repo=&path=&ref=` 代理索引里主题的 `preview.png`（磁盘缓存 24h，不让浏览器直连 GitHub）。非 PNG 或 >256KB → 422 |
| POST | `/api/settings/themes/install-index` | `{id}` 按索引条目安装：`repo`/`path` 由服务端从索引里查，前端只给 id |
| POST | `/api/settings/themes/preview` | `{repo}`：`owner/repo`、GitHub 链接、`/tree/` 深链均可；枚举仓库里所有 `theme.json`，返回 `{ok, error, items:[{repo, ref, path, manifest\|null, error}]}`。60 秒 5 次限流（429），结果缓存 10 分钟 |
| POST | `/api/settings/themes/install` | `{repo, path, ref}` 从 GitHub 安装；或 `{source:"example"}` 安装仓库自带示例。安装即校验（id 格式 / 与内置重名拒绝 / **令牌值白名单** / ≤64KB） |
| GET | `/api/settings/themes/updates` | `?force=true` 回源比 `version`，返回 `{items:{id:{current, latest, has_update, url, error}}}`；10 分钟缓存。无来源的主题 `error="来源未知"` |
| POST | `/api/settings/themes/{id}/upgrade` | 按安装时记录的来源重新拉取覆盖安装 |
| GET | `/api/settings/themes/{id}/export` | 导出 `.tmtheme`（zip：`theme.json` + `preview.png` + `META.json`），`Content-Disposition: attachment` |
| POST | `/api/settings/themes/import` | 上传 `.tmtheme`。名字白名单（只取那三个文件）+ 2MB 上限 + 解压后大小判定 + 路径穿越拦截 |
| DELETE | `/api/settings/themes/{id}` | 卸载（内置 422；卸载当前主题自动回 `noir`） |
| GET | `/api/settings/themes/{id}/preview.png` | 商店随包抓取的预览图（可选存在） |

`_meta`（`plugins[]` 里的每个元素）在 v3.3 增加：`origin`（`{repo, ref, path, kind, installed_at, updated_at}`）、
`origin_url`、`preview_url`、`min_version`、`warn`（站点版本低于 `min_version` 时的提示，只提示不拒装）。

主题值白名单：令牌值只允许颜色 / 长度 / 阴影 / 渐变的写法 —— 字符集 + 函数名（`rgb/hsl/var/calc/*-gradient`）
两层收口，`url()` 仅放行内联 `data:image`，括号与引号必须成对。

环境变量：`THEME_INDEX_URLS`（逗号分隔的索引地址，默认 `Vita0519/tmp-preview-themes`）、
`THEME_RAW_MIRROR`（raw 不通时的镜像前缀）、`THEME_GH_TOKEN`（GitHub API 限额）。

`ttl_defaults` 是**按可见性**区分的默认存活小时数，`0` 表示永久。上传/建外链时若没传 `hours`，
后端就按项目可见性取这里的值（门户默认 6h、链接 12h、私有永久）。`default_expire_action`
取值 `block`（到期停访、保留文件）或 `delete`（到期删文件与记录），新建项目时预选。

`author` 结构：`{name, bio, links:[{type,label,url}]}`，`type` ∈
`github|x|mail|blog|douyin|wechat|bilibili|zhihu|rss|link`（白名单，未知类型落到 `link`）。
`url` 会做规范化：邮箱可只填地址（自动补 `mailto:`），其他不带协议的自动补 `https://`，
`javascript:` / `data:` 之类非 http(s) 协议直接丢弃。门户页顶部据此渲染一行图标链接。

## 分享数据（短 ID）

给「整份状态都在前端」的页面用：页面把一段文本存进来，换一个 8 位 ID，分享链接只带 ID
（`/v/<slug>/#s=<id>`），不再把几十 KB 的 data URL 塞进 URL。写入免登录，所以限额很紧。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/share/{slug}` | 🟢 | body 为任意 UTF-8 文本（≤200KB）→ `{id, expires_at}`。项目须 `active` 且开启分享存储，否则 403；单 IP 每分钟 10 次（429）；单项目累计 50MB（507） |
| GET | `/api/share/{slug}/{id}` | 🟢 | 原样返回写入的文本（`text/plain`，`Cache-Control: max-age=3600`，每次读 `hits+1`）；不存在/已过期 → 404 |
| GET | `/api/projects/{slug}/shares` | 👤/🛡 | 列表 + 统计：`count` / `bytes` / `limit_bytes` / `hits` / `share_enabled` / `ttl_days` / `share_hint` / `share_used_at` / `items`；`limit`（≤500）、`offset` |
| GET | `/api/projects/{slug}/shares/export` | 👤/🛡 | 全量导出 JSON（带 `Content-Disposition`），迁移和排查用 |
| DELETE | `/api/projects/{slug}/shares` | 👤/🛡 | 清空，返回 `{deleted}` |
| DELETE | `/api/projects/{slug}/shares/{id}` | 👤/🛡 | 删单条 |

开关在项目上：`PATCH /api/projects/{slug}` 的 `share_enabled`、`share_ttl_days`
（天，`0` = 跟随项目一起回收）。项目被删/到期删除时分享数据一并删除，到期的由后台清理任务回收
（与孤儿目录清理同一轮，约 30 分钟一次）。命令行用 `agentctl shares <slug>` 管理。

项目详情与列表里还有两个**只读信号**，用于判断「这个项目到底用不用得上分享」：

- `share_hint`：部署/覆盖时扫过项目里的 HTML/JS，出现 `/api/share` 就置 1（只升不降；
  HTML 里只认「真会执行」的位置——`<script>` 内容和标签属性值。正文段落、`<pre>`/`<code>`、
  注释里贴的地址不算，那是文档在讲接口，不是页面在调它）；
- `share_used_at`：第一次真的写进数据的毫秒时间戳（`0` = 还没人存过）。

它们**只影响控制台显示什么**（抽屉里那块默认收起、列表只给这类项目摆入口），
不参与鉴权、不影响任何接口的可用性。

**完整落地案例**（花艺排版站，含页面侧代码、SOP、失败兜底与踩坑）：
[share-case-flority.md](share-case-flority.md)。

## 访客侧

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/meta` | 🟢 | 站点标题 / 在线项目数 / `theme` 色板 / `site_icon` / `tags` 标签规则 / `title_rule` 项目名规则 / `project` 署名信息（SPA 启动用） |
| GET | `/api/public/p/{slug}` | 🟢 | 项目公开信息 + `server_now` |
| GET | `/v/{slug}` | 🟢 | 预览外壳（倒计时、下载、复制链接）；外链项目 **记一次访问后 302 直达目标站**，失效/无权访问 **302 回 `/?gone=1`** |
| GET | `/v/{slug}/` | 🟢 | **302 → `/v/{slug}`**（保留 query、`no-store`）；带尾斜杠的带壳地址归一到无斜杠规范地址，不补这条会掉进控制台 SPA |
| GET | `/p/{slug}` | 🟢 | **302 → `/p/{slug}/`**（保留 query、`Cache-Control: no-store`）：项目页的规范根地址是带斜杠的目录形式。静态项目的入口在子目录（单文件传了 `dir/x.html`）时直接 302 → `/p/{slug}/<entry>` |
| GET | `/p/{slug}/{path}` | 🟢 | 项目文件；无扩展名补 `index.html`（`/p/{slug}/about` 先 302 → `/p/{slug}/about/`，带斜杠的目录地址再用目录 index 响应）；仍无 → 回退到 `entry`（SPA 兜底，不跳转） |
| GET | `/download/{slug}` | 🟢 | zip 下载（静态站需项目开启 `allow_download`，zip 包项目上传时已自动开启）；外链项目没有文件，302 到目标站；失效同样 302 回门户 |
| GET | `/download/{slug}/{rel}` | 🟢 | **单个文件**下载（文件名取原名，中文名走 RFC 5987）；`allow_download=0` → 403；非静态项目（zip 包）自动回落到整包下载；`../` 越界一律 404 |
| GET | `/` | 🟢/👤 | 门户列表（`PUBLIC_PORTAL=1` 或已登录） |
| GET | `/rss.xml`、`/feed.xml` | 🟢/👤 | 门户 RSS（最近 50 个门户可见且未过期项目）；门户不公开且未登录 → 404 |
| GET | `/site-icon` | 🟢 | 自定义站点图标；没上传过 → `404`（页面回落到内置图标） |

`/api/meta` 的 `project` 是署名信息，前端登录页与设置页「关于 / 许可」直接用它，别在别处另抄一份：

```json
{"project": {"name": "tmp-preview",
             "url": "https://github.com/Vita0519/tmp-preview-deploy",
             "author": "vita0519",
             "license": "AGPL-3.0-only"}}
```

来源是 `backend/app/config.py` 的 `PROJECT_*`（可用环境变量覆盖）。**这几项与门户页脚的
`Powered by …` 是 AGPL-3.0 §7(b) 附加条款要求保留的署名，不是可配置的装饰**，详见仓库根目录 `NOTICE`。
| GET | `/site.webmanifest` | 🟢 | 动态 manifest：`icons` 跟自定义图标走，`theme_color` 跟主色走 |
| GET | `/api/health` | 🟢 | 健康检查（容器探针） |

**失效与权限一律用「跳转」表达，不再用 404 页：**

- 项目不存在 / 已删除 / 已过期 / 无权访问 → `302 /?gone=1`。门户本身若需要登录，会继续 302 到 `/admin/login`，因此**不会通过 URL 泄露项目是否存在**。
- `/p/{slug}/{path}` 在 iframe 里被引用时（`Accept: text/html`）→ 返回一张只做一件事的失效页：`window.top.location.replace()` + `<meta refresh>`，把**顶层**窗口带走，不在 iframe 里显示 404。
- **相对路径按地址栏 URL 的目录部分解析**：裸 `/p/{slug}` 没有尾斜杠时，页面里的 `assets/a.js`、`works/x.html`、`fetch('data.json')` 会被算到 `/p/` 下而 404，所以 `/p/{slug}` 一律 302 到 `/p/{slug}/`（不直接出页面）；子目录 `/p/{slug}/about` 命中 `about/index.html` 时同样先 302 到 `/p/{slug}/about/`。预览外壳 `/v/{slug}` 的 iframe 与「新窗口打开」给的也是 `/p/{slug}/`（入口在子目录才指向 `/p/{slug}/<entry>`），不再拼 `index.html`。
- 子资源请求（css/js/png，`Accept` 不含 `text/html`）→ 静默 `404`，避免图片被跳成一张 HTML 页。
- `kind=link` 的项目：`/v/{slug}`、`/p/{slug}/` 都直接 `302` 到 `link_url`，**并在 `302` 之前记一次访问**（`Accept: text/html` 的 GET 才算），所以门户卡片、复制按钮给的都是本站短链 `/v/{slug}`——转发出去照样统计得到。

**入口文件规则**

| 上传内容 | 入口 `entry` | 结果 |
|---|---|---|
| 只有 1 个文件（任意名字、任意类型） | 该文件 | `/v/` 的 iframe 指向 `/p/<slug>/`（实际返回该文件），相对资源基准是目录 |
| 多个文件 + 根目录 `index.html`/`index.htm` | `index.html` | 正常 |
| 多个文件 + 没有 `index.html` | — | **422**，提示改名、拆单文件或改用 zip 上传 |

历史项目（`entry` 为空）仍按「根目录唯一 html」兜底，不会被判成失效。

**标签规则**

自由输入的标签不设上限就会长成一团乱麻，所以规则是硬约束：超了就 `422` + 一句中文说明，
**不静默截断**（截断会让人以为加上了）。规则实现在 `backend/app/tagspec.py`，前端 `src/tags.js` 是同一套镜像。

| 项 | 规则 | 违规返回 |
|---|---|---|
| 每个项目数量 | `tag_max_per_project`（默认 6，设置里可调小到 1–6） | `每个项目最多 3 个标签，你填了 8 个` |
| 单个长度 | 1–12 字（中文按 1 字） | `标签「xxx」太长了：最多 12 个字` |
| 允许字符 | 中英文、数字与 `+ # . - _`（不许空格） | `标签「数据/分析」含有不允许的字符…` |
| 分隔符 | `,` `，` `、` `;` `；` 空白 | — |
| 归一化 | NFKC 全角转半角 + 英文小写 + 去重保序 | `Vue`/`VUE`/`vue` → `vue` |
| 全站池 | ≤ 300 个不同标签 | `全站标签已达 300 个上限，请改用已有标签` |
| 保留标签 | 「推荐」只有 admin 能加/摘 | `「推荐」标签仅管理员可设置，请去掉后再保存` |

写入入口只有 `db.set_tags()` 一处：`POST /api/projects`、`POST /api/projects/link`、
`PATCH /api/projects/{slug}`、`POST /api/projects/bulk`（`tag_add`）都走它。
没人引用的标签会自动回收（改标签、删项目、到期清理时），所以池子不会越用越脏。
批量 `tag_add` 是「合并」语义：已有标签在前，新标签塞到上限为止，塞不下的项目计入返回的 `trimmed`。

**「推荐」是保留标签**（`tagspec.RECOMMEND`，名字写死在代码里，不在设置里改）：

- 权限：非 admin 想加或摘它 → `422`（单个项目）/ `403`（批量 `recommend`）。判断用**差集**——
  `PATCH` 提交的是全量标签，成员编辑一个已被推荐的项目会把「推荐」原样带回，那不算改动，放行。
- 门户：卡片上不按普通标签渲染，而是提升成金色徽章（`data-rec="1"`）；
  `data-tags` 里仍然保留它，所以「按推荐筛选」和搜索「推荐」都能命中。
- 排序：**只在「最新创建」这一档**把带推荐的项目排最前，切到按名称/访问/到期时不插队。
- 标签条：钉在第一位，且不占 `tag_bar_limit` 的数量。
- 数据上它就是一个普通标签，**没有新表也没有新列**，备份/恢复天然兼容（恢复旧备份时，
  那时的推荐状态原样回来）。

两条软限制在设置页能改，都走 `PATCH /api/settings`：

| 字段 | 默认 | 范围 | 作用 |
|---|---|---|---|
| `tag_max_per_project` | 6 | 1–6 | 每个项目最多几个标签；越界值会被夹到合法区间 |
| `tag_bar_limit` | 0 | `0` 或 4–300 | 门户标签条放几个标签；`0` = 全部（默认，横滑查看） |

`GET /api/settings` 与 `GET /api/meta` 的 `tags` 字段会带上生效值
（`max_per_project`、`max_per_project_cap`、`bar_limit`、`bar_limit_max`、`recommend_tag`）。
门户标签条默认全部平铺、左右滑动（`overflow-x:auto` + 两侧渐隐 + 滚轮转横滑）；
管理员把它调小后，超出的才按**被引用次数从多到少**折叠成「还有 N 个」占位，
当前筛选的标签不在条上时会强制顶上去，避免出现「筛选中却看不到选中项」。
旧版本默认值（8/12/16/24）在升级时会被迁移成 `0`（`db._migrate_tag_bar`），手填的其它数字不动。

**到期删除的视觉标记**

`expire_action` 为 `delete` 的项目（到期连目录一起删掉）在所有出现的地方都会被标出来：

- 门户卡片：`class="card del"` + 琥珀色左边条（`::before`）+ 「到期删除」徽章 `.deltag` + 进度条改琥珀；
- 门户列表行：`class="row del"`，同样带徽章；
- 预览页 `/v/{slug}` 顶栏：带 `.deltag` 徽章（窄屏只留图标）；
- 卡片上还有 `data-act="delete|block"`，方便脚本按到期动作筛。

**配色系列 / 主题色**

`GET /api/meta` 与 `GET /api/settings` 都带 `theme` 字段：

| 字段 | 说明 |
|---|---|
| `accent` | 实际生效的主色（可能是被压深后的值，见 `adjusted`） |
| `raw` | 用户填的原值 |
| `adjusted` | `accent != raw`，浅色被可读性兜底压深过 |
| `hover/soft/line/deep/light/rgb` | 由 `accent` 派生（与 `frontend/src/theme.js` 同公式） |
| `neutral` | 整套中性色：`bg` `bg-2` `bg-deep` `surface-2` `surface-3` `ink` `ink-2` `ink-3` `ink-4` `line` `line-2` `ink-rgb` `bg-rgb` |
| `series` / `series_name` | 当前系列 key 与名字 |
| `custom` | 主色不属于任何一套系列（手改过） |
| `series_list` | 全部 6 套系列，每套带 `key/name/desc/use/accent/neutral` |

`PATCH /api/settings {"theme_series": "tech"}` 换整套配色：系列决定中性色画布，并把主色换成该系列的
（除非同一请求里也给了 `theme_accent`，那就以 `theme_accent` 为准——允许选完系列再微调）。
`theme_accent` 接受 `#abc` / `abc` 简写，非法值静默回落 `#2563eb`。未知的 `theme_series` 回落 `classic`。

服务端渲染的页面把变量写进 `:root`（`--brand*` + `--bg/--ink/--line` 一整套），控制台启动时用
`/api/meta` 的同一份色板覆盖。设置页的 6 张系列卡就是按 `series_list` 里每套的真实配色渲染的缩略图，
点一下即时预览，不保存则离开页面自动回滚。

主色只当强调色用，**跟白底的对比度低于 3:1 会等比压深**（色相不变，见 `theme.readable()`），
避免选个淡黄导致按钮上的白字和浅底上的主色文字一起看不见。

**站点图标**

`POST /api/settings/icon` 上传自定义 favicon，落在 `DATA_DIR/branding/site-icon.<ext>`，**只保留一份**：

| 校验 | 不通过时 |
|---|---|
| 后缀 ∈ `png / svg / ico / jpg / jpeg / webp` | `422` |
| 文件非空 | `422` |
| ≤ 512KB | `422` |
| `.svg` 头部得真像 SVG | `422` |

`site_icon` 字段在所有接口里形状一致：
`{custom, url, ext, size, max_kb, formats}`。没上传时 `custom=false`、`url=""`，前端据此回落到内置图标。
`url` 里带 `?v=<mtime>`，换图后不会被浏览器老缓存卡住。
门户页的 `<link rel="icon">`、`apple-touch-icon`、`/site.webmanifest` 的 `icons` 全部跟着它走；
`theme_color` 则跟主题色走，手机加到主屏后标题栏也是当前主色。

**门户页脚**

RSS 入口固定在门户页脚右下（`<footer class="pfoot">`），与左侧「站点标识 · 公开项目数」同一行，
不再占用顶栏按钮位；`<link rel="alternate" type="application/rss+xml">` 同时在 `<head>` 里，阅读器可直接发现。
页脚用 `margin-top:auto` 贴住视口底部，项目少时页面也不会在中间断层。

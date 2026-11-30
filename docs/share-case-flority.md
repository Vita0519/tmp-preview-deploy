# 案例：花艺排版（flority）接入分享短 ID

这份文档拿一个**真实上线**的项目当样板，讲清楚「分享数据短 ID」这个通用能力怎么用：
页面侧要写什么、服务端边界在哪、失败怎么兜、上线后怎么运维。

- 例子站点：`https://pre.allfather.top/v/flority-cn-v2`（花艺排版，纯前端单页 + 抠图）
- 能力接口：`POST /api/share/<slug>`、`GET /api/share/<slug>/<id>`（见 [api.md](api.md) 的「分享数据（短 ID）」）
- 页面侧封装：`skills/tmp-preview-agent/examples/pv-share.js`（本案例没直接用，代码更贴合自身状态机，逻辑等价）

---

## 一、先看效果

这个站的分享是把「整份作品状态」塞进 URL `#` 后面：背景色、每支花的位置/大小/旋转/层级/文字、
自定义花材的图片（data URL）、花瓶图片与变换。

| | 接入前 | 接入后 |
|---|---|---|
| 链接形态 | `#v2:<base64>`，把整份 JSON 编进去 | `#s=<8 位 ID>` |
| 长度 | 36 KB ~ 72 KB（带两三张自定义图就到几十 KB） | **53 个字符** |
| 在 IM 里 | 粘进微信/WhatsApp 会被折行、截断、点不开 | 和普通短链一样，一眼能看完 |
| 谁保存数据 | 链接本身 | 服务平台（可设有效期、可清空） |
| 老链接 | — | **照旧能打开**（双格式共存） |

```
接入前：https://…/p/flority-cn-v2/#v2:eyJuIjoi5bCP5p-ofOWFq…

接入后：https://…/p/flority-cn-v2/#s=FMrd9FtT
```

---

## 二、什么项目适合用这个能力

它解决的是「**前端状态太大，塞不进 URL**」这一类问题，不是网盘，也不是数据库。

| 适合 | 不适合 |
|---|---|
| 整份状态都在前端的单页（排版编辑器、名片、海报、计算器配置） | 需要登录/权限的数据（这里写入是匿名的） |
| 状态里含图片等二进制（转 data URL 后几十 KB 起步） | 需要业务查询、条件筛选的数据（没有查询能力，只能按 ID 取） |
| 分享一次、对方打开就还原，不需要长期保存 | 要求永久归档（默认跟随项目回收，最迟项目删了就没） |
| 同一份内容会被反复分享 | 高写入频率（单 IP 每分钟 10 次，是明确的限流） |

判断标准一句话：**「除了这个链接的人，别人不该看到；过期了也无所谓」——适合。
「这是个要长期存在、能被搜索/统计的资源」——不适合，那该用真的存储。**

---

## 三、前置条件（三条，缺一不可）

1. **站点版本 ≥ 3.0.0**（`GET /api/health` 或控制台右下角看版本；老版本没有这两个接口）
2. **目标项目已开启分享存储**：默认是关的，必须显式开
   ```bash
   agentctl set flority-cn-v2 --share --share-ttl 30
   ```
   控制台也可以：项目抽屉 →「分享数据」→ 开启
3. **页面与接口同源**：页面在 `https://站点/p/<slug>/` 或 `/v/<slug>`，接口在 `https://站点/api/share/…`。
   同源就没有跨域问题，也不需要任何 Key —— **页面侧拿不到、也不该拿到 API Key**。

> 为什么默认关闭：写入是匿名的，任何人知道 slug 就能往里塞 200KB。默认关 + 需要显式开启 +
> 限量限流，是把这个能力限定在「我知道我在干什么」的项目上。

---

## 四、SOP：从零到能发短链

### 步骤 1 · 确认项目状态，开能力

```bash
# 站点活着、版本够
agentctl health                       # 期望：v3.1.0 或更高（3.0.0 起有分享接口，3.1.0 起按信号显示）

# 开分享存储，有效期 30 天（0 = 跟随项目一起回收）
agentctl set <slug> --share --share-ttl 30

# 确认开上了
agentctl show <slug> | grep -i 分享     # 或在控制台抽屉里看「分享数据 · 已开启」
```

**验收**：`agentctl shares <slug>` 返回 `已开启` 和 `0 条`，而不是「版本太旧」或 403。

> 控制台从 3.1.0 起按信号显示：**部署时扫到页面里有 `/api/share`、或真的存过一次数据、或开关已经打开**
> 的项目，抽屉里那块才自动展开；其余项目收成一行「分享数据 · 未启用（页面调用 /api/share 才需要）」。
> 所以照这份 SOP 走完步骤 3（页面里真正调接口）再重新部署一次，控制台就会自己亮起来，不用手动翻。

### 步骤 2 · 想清楚要存什么（只存一份「权威状态」）

案例存的是：`{ n: 作品名, bg: 背景色, p: [每支花的位姿…], a: {自定义花材图}, v: 花瓶 }`，
序列化成 JSON → base64url。**关键决定：存「重建画面所需的最小集合」，不存成品图**。

| 存法 | 200KB 能装多少 | 收件人体验 |
|---|---|---|
| 成品 PNG | 1 张都够呛 | 只能看，不能改 |
| 矢量状态 + 压缩图（本案例） | 十几次分享 | 能看、能接着改 |

### 步骤 3 · 页面侧：写入（分享按钮那一刻）

最小实现（不依赖任何库）：

```js
const SHARE_API = '/api/share/';
const SHARE_MAX = 190 * 1024;          // 服务端 200KB，留点余量

function shareSlug() {                  // 从地址栏取 slug，换项目不用改代码
  const m = location.pathname.match(/\/(?:p|v)\/([A-Za-z0-9._-]+)/);
  return m ? m[1] : '<兜底 slug>';
}

async function sharePut(payload) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 12000);   // 别让用户干等
  try {
    const res = await fetch(SHARE_API + encodeURIComponent(shareSlug()), {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain;charset=utf-8' },
      body: payload,                                    // 纯文本，服务端不解析
      signal: ctl.signal
    });
    if (!res.ok) return null;
    const data = await res.json();
    return data && data.id ? data.id : null;
  } catch (e) {
    return null;                                        // 断网/没开/限流，统一当失败
  } finally {
    clearTimeout(timer);
  }
}
```

三个细节，别省：

1. **超时**：`AbortController` + 12 秒，否则弱网下按钮会一直转圈。
2. **失败一律返回 null**，由上层决定兜底，不在这一层弹错。
3. **slug 从地址栏推**，别写死——同构页面换个项目部署就自动生效。

### 步骤 4 · 页面侧：读取（打开链接那一刻）

```js
async function shareGet(id) {
  try {
    const res = await fetch(SHARE_API + encodeURIComponent(shareSlug()) + '/' + encodeURIComponent(id));
    if (!res.ok) return null;          // 404 = 过期/被清/不存在
    return await res.text();
  } catch (e) {
    return null;
  }
}
```

读取时**必须分三种情况**，案例的 `loadFromHash()` 就是这么写的：

| 链接 | 处理 |
|---|---|
| `#s=<8 位>` | 先 `shareGet()` 取原文；取不到 → 明确提示「分享内容已失效」，**不要**静默白屏 |
| `#v2:<base64>` | 本地解码（老链接，永远保留这条路） |
| 裸 base64 | 更老的格式，继续兼容 |

### 步骤 5 · 加一层「不重复写」的缓存

限流是 **单 IP 每分钟 10 次**。用户连点三次分享就会吃 429。案例的做法：

```js
let _shareLastPayload = '', _shareLastId = '';

async function generateShareLink() {
  const b64 = await buildSharePayload();
  const base = location.origin + location.pathname;

  if (b64.length <= SHARE_MAX) {
    // 同一份内容 → 直接复用上次的 ID
    if (_shareLastPayload === b64 && _shareLastId) return base + '#s=' + _shareLastId;

    const id = await sharePut('v2:' + b64);      // 存的时候带前缀，见「坑 1」
    if (id) {
      _shareLastPayload = b64; _shareLastId = id;
      return base + '#s=' + id;
    }
  }
  // 存不了（没开 / 超限 / 断网 / 本地 file:// 打开）→ 退回老长链，功能不瘫
  return base + '#v2:' + b64;
}
```

要点：

- **缓存按内容哈希做键**（案例直接用 payload 字符串比较，够用且零依赖）；
- **超 190KB 直接不发请求**，省一次必然失败的往返；
- **兜底永远是老长链**：短链是优化，不是唯一路径。接口挂了用户照样能分享，只是链接长点。

### 步骤 6 · 运维：看 / 导出 / 删 / 清空

```bash
agentctl shares <slug>                        # 条数、占用、被读次数、每条明细
agentctl shares <slug> --json                 # 给程序读
agentctl shares <slug> --export --out d.json  # 导出（换机器、排查）
agentctl shares <slug> --rm <id>              # 删一条（比如分享错了）
agentctl shares <slug> --purge --yes          # 清空（所有短链立刻失效）
agentctl set <slug> --share-ttl 7             # 改有效期（只影响之后写入的）
agentctl set <slug> --no-share                # 关掉，前端再写就是 403
```

控制台等价入口：项目抽屉 →「分享数据」（开关、有效期、统计、记录列表、导出、清空）。
3.1.0 起这块默认收起，只有「页面调了 `/api/share` / 存过数据 / 开关已开」的项目才自动展开，
和 `agentctl shares <slug>` 的提示是同一套判断。

**验收命令**（三条，够判断服务端是否正常）：

```bash
# 1) 写一条
curl -X POST -H 'Content-Type: text/plain' --data-binary '{"t":"hello"}' \
     https://<站点>/api/share/<slug>
#    → {"id":"aB3xY9Kd","expires_at":1798603224014}

# 2) 读回来
curl https://<站点>/api/share/<slug>/aB3xY9Kd
#    → {"t":"hello"}   响应头带 Cache-Control: max-age=3600

# 3) 收尾
agentctl shares <slug> --rm aB3xY9Kd
```

---

## 五、参考实现逐段说明（花艺站 `index.html`）

| 函数 | 位置 | 干什么 | 为什么这么写 |
|---|---|---|---|
| `shareSlug()` | 1403 | 从 `location.pathname` 正则取 slug | 同一份代码换项目部署零改动；`file://` 打开时退回兜底值 |
| `sharePut()` | 1409 | POST 原文换 ID | 12 秒超时 + 失败静默返回 null，把决策权交给上层 |
| `shareGet()` | 1429 | 按 ID 取原文 | `!res.ok` 一律当「没有」，404/403 一个处理分支 |
| `buildSharePayload()` | 1439 | 组装状态 → base64url | 自定义图先缩到 420px WebP 再进 payload，压到几十 KB |
| `generateShareLink()` | 1469 | 短链优先 + 内容缓存 + 长链兜底 | 三条策略收在一个函数里，调用方只有一句 `await` |
| `loadFromHash()` | 1968 | 三种格式的入口 | 先取 `#s=`，再解 `v2:`，最后兼容裸 base64 |
| `wizCopyLink()` | 1840 | 复制链接 + 文案区分 | 短链说「分享链接已复制（短链）」，长链才提示「可能被截断」 |

**为什么存 `v2:` 前缀而不是裸 base64**：见下面「坑 1」。前缀让存储内容**自解释**，
读的时候走和长链完全相同的解析分支，少一份逻辑就少一个 bug。

---

## 六、失败路径对照表（页面该有什么表现）

| 服务端 | 触发条件 | 页面应该做什么 |
|---|---|---|
| 403 | 项目没开分享 / 项目已到期 | 静默退回长链；运维侧检查 `--share` 是否开了 |
| 413 | 单条 > 200KB | 静默退回长链（案例在发请求前就用 190KB 预判，省一次往返） |
| 429 | 同 IP 每分钟 > 10 次 | 静默退回长链；如果频繁发生，说明缺「内容缓存」 |
| 507 | 单项目累计 > 50MB | 静默退回长链 + 提示运营清理（`--purge` / 导出后清） |
| 404 | ID 不存在 / 已过期 | **明确提示**「分享内容已失效」，别让人对着空白画布猜 |
| 网络错误 | 断网、接口 5xx | 静默退回长链 |

一条原则：**写入失败可以静默兜底，读取失败必须让人知道。**

---

## 七、踩过的坑（都是真事）

1. **存裸 base64，读回解析失败**
   第一版 `sharePut(b64)` 存的是不带前缀的 base64url，`loadFromHash()` 看到不带 `v2:` 就走
   「老式裸 base64」分支，`atob()` 遇到 `-`/`_` 直接抛错 → 收件人拿到空作品，且页面不报错。
   修法：存 `'v2:' + b64`，让内容自己说明格式。**端到端测试必须真的开一个新浏览器环境打开链接，
   只看「链接生成成功」是抓不到这个的。**

2. **服务端会拦裸 UA**
   用 `urllib` 默认 UA（`Python-urllib/3.10`）直接 `GET /api/share/…` 会被站点回 403，
   换成正常 UA 就 200。写脚本自测时带上 `User-Agent`，别误判成「接口没开」。

3. **提示 toast 只有 1 秒**
   失效提示一闪而过，自动化里用固定 `sleep` 断言必翻车，改成等元素出现
   （`wait_for_function` 轮询 `#toast.show` 且文本含「失效」）。

4. **项目体积拖慢部署**
   这个站带 81MB 抠图模型，每次 `agentctl deploy` 全量上传约 6 分钟，Cloudflare 会 524。
   与分享能力无关，但提醒：**验证分享时优先用线上现成部署，别为了几行改动反复全量传。**

---

## 八、迁到你自己的项目：检查清单

- [ ] 页面状态能序列化成 JSON，且压缩后 < 190KB（图片先缩尺寸、转 WebP）
- [ ] 站点 ≥ 3.0.0，项目 `--share` 已开，`--share-ttl` 按用途设（7 天 / 30 天 / 0）
- [ ] 写入有超时（≤15s）和失败兜底（回到长链或本地保存）
- [ ] 读取认三种格式：`#s=` / `#v2:` / 老格式，老链接不能失效
- [ ] 读取失败有明确提示，不是白屏
- [ ] 同一份内容重复分享复用 ID（否则容易吃 429）
- [ ] 分享文案区分「短链」和「长链可能被截断」
- [ ] 端到端验证过：新开无痕窗口 / 换设备打开链接，图片和文字都在
- [ ] 运营侧知道 `shares --export` 和 `--purge` 在哪、什么时候用

---

## 九、接口速查

```http
POST /api/share/{slug}
  Content-Type: text/plain; charset=utf-8
  body: 任意 UTF-8 文本（≤200KB）
  → 200 {"id":"aB3xY9Kd","expires_at":1798603224014}
  → 403 项目未开分享/已到期 | 413 超限 | 429 限流 | 507 项目额度满

GET /api/share/{slug}/{id}
  → 200 text/plain（Cache-Control: public, max-age=3600，每次读 hits+1）
  → 404 不存在或已过期
```

管理接口（仅项目所有者 / 管理员）：

```http
GET    /api/projects/{slug}/shares          # 列表 + 统计（count/bytes/limit_bytes/hits/share_enabled/ttl_days）
GET    /api/projects/{slug}/shares/export   # 全量导出 JSON
DELETE /api/projects/{slug}/shares          # 清空
DELETE /api/projects/{slug}/shares/{id}     # 删单条
```

生命周期：项目删除 / 到期删除时连带清理；`share_ttl_days` 到点的由后台任务回收
（与孤儿目录清理同一轮，约 30 分钟一次）。

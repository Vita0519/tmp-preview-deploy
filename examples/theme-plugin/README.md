# 主题插件格式（theme.json）

tmp-preview 的主题是一个**纯声明式的 JSON 清单**：一整套 CSS 语义令牌（`--var`），
不含任何可执行代码。把 `theme.json` 放进任意公开 GitHub 仓库，别人就能在
**设置 → 外观 → 主题商店** 里输入仓库地址一键安装。

最小可用目录结构（推到仓库根目录或任意子目录都可以，商店会枚举整仓库找 `theme.json`）：

```
your-repo/
└── theme.json          # 必须；也可放 themes/xxx/theme.json，支持多套并存
└── preview.png         # 可选；商店安装时一并抓取（PNG，≤256KB）
```

## 字段说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | ✅ | `^[a-z0-9][a-z0-9-]{1,39}$`，全站唯一，不能与内置主题重名 |
| `name` | ✅ | 显示名（≤40 字） |
| `mode` | ✅ | `dark` / `light`，决定主色派生的对比度尺子与缺省基底 |
| `version` |  | 语义化版本，仅展示 |
| `author` / `homepage` / `desc` |  | 展示用 |
| `default_accent` |  | 默认主色（`#rrggbb`），用户仍可在设置里微调 |
| `accents` |  | 推荐主色列表（≤12 个） |
| `min_version` |  | 需要哪个站点版本起，如 `3.3.0`。低于它**只提示不拒装**（缺的令牌会回落基底） |
| `vars` |  | 语义令牌表，**可以只写要覆盖的键**，缺省回落到同模式基底 |

同目录放一张 `preview.png`（480×300 左右，≤256KB），商店卡片会用它当缩略图；没有就按主色派生渐变色块。

### 值的限制（v3.3 起收紧）

令牌值只收「颜色 / 长度 / 阴影 / 渐变」这四类写法：

- 函数只认 `rgb` `rgba` `hsl` `hsla` `color-mix` `var` `calc` `min` `max` `clamp` 与各种 `*-gradient`；
- `url()` 只放行内联 `data:image`（内置主题的下拉箭头就是这种），**外链一律拒收** —— 主题是第三方内容，
  一个 `url(https://…)` 就等于让每位访客的浏览器外连一次；
- `{}` `<>` `;` `@` `\` 与 `expression(` 一律拒收；括号和引号必须成对（未闭合的 `(` 会吞掉
  `:root` 里后面所有令牌）。

## `vars` 语义令牌

只列常用的；完整清单见 [`backend/app/builtin_themes/noir.json`](../../backend/app/builtin_themes/noir.json)。

| 令牌 | 作用 |
|---|---|
| `--scheme` | `dark` / `light`，浏览器原生控件配色 |
| `--bg` `--bg-2` `--bg-deep` | 画布（页面底、渐变起手、更深处） |
| `--surface` `--surface-2` `--surface-3` | 容器三级（卡片 / 次级 / 三级填充） |
| `--ink` `--ink-2` `--ink-3` `--ink-4` | 文字四级（正文 / 次要 / 弱 / 更弱） |
| `--ink-rgb` `--bg-rgb` | rgba 拼色通道（悬浮层、毛玻璃都用它） |
| `--line` `--line-2` | 描边两档 |
| `--warn` `--warn-soft` `--warn-line` | 琥珀警示族 |
| `--warn-grad` | 「到期后自动删除」卡片左侧警示条的渐变（默认 `linear-gradient(180deg,#fbbf24,#d97706)`） |
| `--danger` `--danger-soft` `--danger-line` | 危险红族 |
| `--scrim` `--glass` | 遮罩、毛玻璃顶栏 |
| `--tip-bg` `--tip-ink`、`--toast-bg` `--toast-ink` `--toast-line` | 工具提示 / 轻提示 |
| `--skel-a` `--skel-b` | 骨架屏微光 |
| `--scroll-thumb` `--scroll-thumb-hover` | 滚动条 |
| `--shadow-1` `--shadow-2` `--shadow-pop` `--shadow-panel` `--shadow-drawer` `--edge` | 阴影分档（`--edge` 是卡片顶部的受光高光） |
| `--select-arrow` | select 下拉箭头（data-uri，无法用 currentColor） |

### 推荐标记（v3.3+）

门户里被标成「推荐」的项目会用一套金色「奖章」标记（卡片顶部金边、徽章、标签条 chip、后台列表星标）。
它们现在也是令牌，主题可以整套换掉色相 —— 比如纸感主题换成墨绿、终端主题换成荧光绿。

| 令牌 | 作用 | 默认 |
|---|---|---|
| `--rec` | 实底金（徽章底色 / 顶部金边 / 星标） | `#EF9F27` |
| `--rec-hover` | 悬停亮一档 | `#F5B143` |
| `--rec-deep` | 深金（标签条 chip 选中底色） | `#BA7517` |
| `--rec-edge` | 更深一档（选中态描边） | `#8a5a06` |
| `--rec-ink` | 金底上的文字 | `#2b1a00` |
| `--rec-ink-soft` | 金底上次要文字（chip 的 ×） | `#6b4a0a` |
| `--rec-ink-on` | 深金底上的文字 | `#fff6e2` |
| `--rec-rgb` | 半透明金用的 rgb 通道（边框、呼吸光晕） | `239,159,39` |

> 想让推荐标记**跟着主题走**就覆盖这几个键；想让它**永远是金色**（作为全站统一的奖章语义）就一个都不写，
> 缺省回落到下面的默认值，跟以前完全一样。

### 可选布局令牌（v2.4+）

不写就保持默认外观；只收安全取值，写错会安装失败并提示。

| 令牌 | 作用 | 默认 | 取值限制 |
|---|---|---|---|
| `--track-h` | 门户倒计时条高度 | `3px` | 1–12px |
| `--track-seg` | 分段长度，非 0 即启用细分段样式 | `0`（连续线） | 0–99px |
| `--track-gap` | 段间空隙 | `2px` | 0–99px |
| `--track-radius` | 倒计时条圆角 | `99px` | px |
| `--track-bg` | 倒计时条底槽色 | 正文色 10% | 颜色值 |
| `--track-glow` | 进度发光（box-shadow） | `none` | 阴影值 |
| `--card-radius` | 门户卡片圆角 | `12px` | px |
| `--font-num` | 倒计时数字字体 | 继承 | 字体族 |

内置示例：`ticker`（刻度，深色）、`paper`（纸感，浅色）。剩余 <2 小时的倒计时条会缓慢呼吸（尊重"减少动态效果"）。

> `--brand` `--brand-hover` `--brand-ink` `--brand-soft` `--brand-line` `--brand-deep` `--brand-light` `--brand-rgb`
> **不进清单**：它们由用户主色（`default_accent` 或用户微调值）按 `mode` 实时派生，
> 清单里写了也会被忽略。深浅两把尺子保证主色在按钮（白字）和画布（文字/徽标）上都 ≥3:1。
> `--brand-ink` 是「主色底上的文字色」，会自动在白与近黑之间挑对比度高的那个 ——
> 所以浅主色（比如石板 `#94a3b8`）上按钮文字会自动变深，不会糊成一片。

## 发布与分享

### 路线一：直接发仓库（最省事）

1. Fork 本仓库或新建仓库，复制本目录的 `theme.json` 改成你的配色；
2. 推送到 GitHub（仓库公开）；
3. 把 `owner/repo`（或仓库链接）发给任何人，对方在 **主题商店 → 自定义源** 粘贴即可安装。

本仓库自带的示例（本文件所在目录）也可以直接体验：主题商店 →「装示例插件」，无需外网。

### 路线二：进商店索引（别人能搜到）

索引仓库是 [Vita0519/tmp-preview-themes](https://github.com/Vita0519/tmp-preview-themes)，
站点后台「主题商店 → 精选 / 全部」列的就是它的 `index.json`。整套流程：

```bash
# 1. 生成（拿内置 noir/ivory 当底，按主色色相染色，只动色相不动亮度）
python scripts/theme_new.py --id mytheme --name 我的主题 --accent "#7c5cff" --out themes/mytheme

# 2. 改 desc / author，想微调就手改 theme.json 里的十六进制值

# 3. 校验：白名单、id、preview.png、min_version 全查一遍（索引仓库 CI 跑同一份）
python scripts/theme_check.py themes/mytheme
```

4. 在索引仓库 `index.json` 的 `themes` 数组里加一条（字段见该仓库 README）；
5. 提 PR，CI 过了就会出现在所有人的商店里。

### 打包传阅（不上 GitHub）

主题商店 →「已安装 → 导出」会给你一个 `.tmtheme`（zip：`theme.json` + `preview.png` + `META.json`），
对方「导入主题包」就能装。2MB 上限，只认这三个文件名，路径穿越会被挡掉。

### 更新

装了索引/仓库里的主题后，「已安装」里会标出有新版并给升级按钮 —— 前提是安装时记下了来源
（`origin.json`）。本地导入的主题没有来源，只能卸载重装。


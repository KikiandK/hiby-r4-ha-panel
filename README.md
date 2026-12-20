# HiBy R4 × Home Assistant 控制面板

在 Home Assistant 里放一块专门控制 **海贝 HiBy R4** 播放器的面板：看当前在播什么、切歌/暂停、拖音量、看实时歌词，还能直接搜 Apple Music 点歌（单曲或「播放该歌手全部」）。

R4 本体是 Android 播放器，没有官方远程 API；本项目用「**R4 端桥接 App + HA 自定义组件 + 单页网页面板**」三件套实现，不依赖 ADB / 无线调试，全部走局域网 HTTP。

> 配套的 R4 桥接 App 单独开源：[KikiandK/android-media-control-bridge](https://github.com/KikiandK/android-media-control-bridge)（GPL-3.0）

---

## 截图

> 截图使用本地 mock 演示数据（歌手「示例歌手」、歌曲《晚风》）渲染，不含任何真实播放记录或个人信息。

![桌面端面板](docs/screenshots/panel-desktop.png)

搜索点歌（浮层里置顶歌手「播放全部」）：

![搜索点歌](docs/screenshots/panel-search.png)

窄屏 / R4 竖屏自适应：

<img src="docs/screenshots/panel-mobile.png" width="380" alt="窄屏面板">

---

## 功能

| 模块 | 能力 |
|---|---|
| 正在播放 | 封面、歌名、歌手/专辑、进度条（可点击跳转）、播放/暂停状态 |
| 播放控制 | 上一首 / 播放暂停 / 下一首，点完立刻进入「启动中」补偿轮询，直到真正播起来 |
| 音量 | 拖动条控制 R4 系统媒体音量（0–100），带防误触：横向位移 ≥6px 才生效，90ms 节流 |
| 状态栏 | R4 在线状态、电量（充电显示 ⚡）、当前音量 |
| 实时歌词 | LRCLIB 同步歌词，当前行居中高亮、上下淡出；按曲目缓存 300 首（LRU） |
| 搜索点歌 | 顶部搜索框（420ms 防抖）→ Apple Music 目录搜索；点单曲用 `playFromSearch` 播放并核对实际曲目；搜到歌手置顶「播放全部」 |
| HA 生态 | 可选 `command_line` 状态/音量传感器、`shell_command` 控制脚本、音量 `number` 滑块 |
| 稳定性细节 | 版本哨兵（`version.txt` 与页面内嵌版本不一致自动硬刷新）、封面 blob 拉取、离线/无会话错误提示 |

---

## 整体思路

先说结论：**能在局域网里稳定的做法，是让 R4 自己当服务端，HA 只做展示与转发。**

1. **为什么要在 R4 上放一个 App？**
   Apple Music / HiBy Music 等播放器的状态在 Android 的 `MediaSession` 里，只有设备上的应用（拿到「通知使用权」）才能读取并发送 `TransportControls`。所以在 R4 上装一个极小的前台服务 App，暴露一族 HTTP 接口：`/nowplaying`、`/art`、`/battery`、`/play`、`/pause`、`/toggle`、`/next`、`/prev`、`/seek`、`/volume`、`/open`、`/search`、`/psearch`。这样 HA、电脑、手机都能用普通 HTTP 控制它，不需要 ADB，也不怕重启后端口变化。

2. **为什么搜索点歌要经过 HA 服务端代理？**
   Apple Music 的目录接口 `amp-api.music.apple.com` 对 `Origin` 有要求（只放行 `https://music.apple.com` 等），浏览器从 HA 的地址直接请求会被 CORS 拦截。于是放一个 HA 自定义组件 `hiby_am`，由服务端（没有 CORS 概念）去请求：
   - 自动从 `music.apple.com/cn/browse` 的页面 / JS bundle 里抓内嵌的 developer token（挑选 `kid=WebPlayKid` 那条），内存缓存 6 小时，401/403 时自动重抓一次；
   - 对面板暴露同源的 `/api/hiby_am/search`、`/api/hiby_am/play`、`/api/hiby_am/health`。

3. **为什么点歌用 `playFromSearch` 而不是深链？**
   实测发现给 Apple Music 发 `music.apple.com` 深链，多数情况下只会跳到专辑/歌曲页面，不会自动开始播放；而 `ACTION_MEDIA_PLAY_FROM_SEARCH`（桥接里的 `/psearch`）能让 Apple Music 自己搜索并起播。
   另外曲目匹配有偏差（例如带演唱者会匹配到 remix），所以组件里的逻辑是：
   - 先用歌名（或歌名+歌手）调 `/psearch`；
   - 等 2.5 秒读 `/nowplaying` 做归一化比对（去括号/大小写/标点）；
   - 不一致再带上歌手名重试一次；
   - `mode=artist` 直接把歌手名交给 Apple Music，让它按艺人热门曲排好整个队列，配合面板上的「播放全部」卡片。

4. **为什么面板同时有「直连桥接」和「走 HA」两条路？**
   - 状态轮询（1.5s）、封面、电量、播放控制：浏览器**直连** R4 的 `:8765`。轮询频繁，绕开 HA 更轻，封面也能直接以 blob 方式带 `X-Secret` 拉取（`<img src>` 无法加自定义请求头）。
   - 搜索与点歌：走 HA 同源的 `/api/hiby_am/*`，避开 CORS。
   - 面板配置（桥接地址与 secret）放在与 `index.html` 同目录的 `config.js`，这个文件被 `.gitignore` 忽略，不进入仓库。

5. **为什么用 iframe 面板，而不是 HACS 前端卡片？**
   HA 的 YAML 看板支持 `panel` 模式 + `iframe`，整页加载 `/local/hiby/index.html`。好处是零前端构建链、改完刷新即生效、样式完全自由；静态目录可能被 HA 强缓存 31 天，所以用 `?v=YYYYMMDD` 参数 + `version.txt` 版本哨兵兜底。

---

## 架构

![架构图](docs/architecture.svg)

```
浏览器（HA 侧栏「Hiby」）
   │  同源 HTTP：/local/hiby/* + /api/hiby_am/*
   ▼
Home Assistant Core
   ├─ Lovelace YAML 看板：ui-hiby.yaml（panel → iframe）
   ├─ 静态文件：www/hiby/{index.html, version.txt, config.js}
   ├─ 自定义组件：custom_components/hiby_am（搜索代理 / 点歌转发 / token 缓存）
   └─ 可选：scripts/hiby_http_ctl.py + command_line 传感器 + shell_command
   │
   │  LAN HTTP :8765（X-Secret）
   ▼
HiBy R4 · Media Control Bridge App
   ├─ Android MediaSession（Apple Music 为主，HiBy Music 等同样适用）
   └─ 系统媒体音量 streamVolume（0..100）

外部依赖：
   浏览器 → lrclib.net（歌词，HTTPS）
   HA   → music.apple.com / amp-api.music.apple.com（搜索目录，HTTPS）
```

### 运行时关键逻辑

- **轮询**：面板每 1.5s 请求一次 `/nowplaying`；封面每 20s 重拉一次（`/art?t=时间戳` 防缓存）；`/battery` 随轮询刷新。状态变化（换歌/播放状态变）立即触发歌词同步。
- **进度条**：拖动期间暂停回写（`seeking` 标志），松手时 `POST /seek?ms=`；避免 1.5s 轮询把进度条弹回去。
- **音量**：把 R4 的 `streamVolume / streamMaxVolume` 映射为 0–100%；只有按住并横向移动 ≥6px 才开始拖动（防止手指划过把音量打到 0），拖动时立即更新 UI，并以 90ms 节流发送 `POST /volume?index=N`；误触/单击不发送。
- **歌词**：LRCLIB 依次尝试 `get(歌手,歌名)` → `get(歌手,去括号歌名)` → `search(歌手 歌名)` → `search(歌名)`；与 Apple 时长相差 >12s 判为版本不对而丢弃，3–12s 之间按比例拉伸时间轴；`localStorage` 以 `歌手|歌名` 为键，最多 300 首、命中刷新、超限淘汰最旧；播放位置额外提前 1s 以贴合听觉。
- **版本哨兵**：页面每 60s 拉 `version.txt`，与内嵌 `VER` 不一致就带 `?fresh=1` 刷新；`?fresh=1` 跳过检查防止死循环。
- **启动补偿**：点击播放/切歌后设置 `spinUntil`（9s 或 15s），期间若还没在播则 600ms 快轮询，直到状态变成播放中，并在底部提示「启动中（Apple Music 从停止状态恢复约需 3–6 秒）」。

---

## 扩展思路：让 R4 跟着生活节奏走

面板解决的是「想控制它时，它就在手边」；更大的价值在于——**R4 从此是 HA 里一个可读、可写、可编排的播放器**。状态有实体（`sensor.hiby_zhuang_tai`、音量传感器），动作有命令（`shell_command.hiby_*`、`/api/hiby_am/play`），剩下的交给规则：该响的时候响起，该停的时候停下，不用再掏手机找面板。

### 可玩方向

| 场景 | 触发信号 | 动作 | 说明 |
|---|---|---|---|
| 回到电脑前，接着听 | 电脑解锁 / 恢复活跃 | `shell_command.hiby_play` | 只恢复「离开前确实在播」的情况，见下方骨架 |
| 离开电脑，音乐让路 | 锁屏 / 休眠 / 闲置 20 秒 | `shell_command.hiby_pause` | 暂停前记下恢复标记，避免误恢复 |
| 到家即开场 | 手机连上家里 Wi-Fi / 到家围栏 | 点播固定歌单或 `mode=artist` 连播，音量 20–30 | 与玄关灯、空调场景同批触发 |
| 出门自动收尾 | 全家离家 / 家中无人 | `shell_command.hiby_pause` | 保留进度，回来从原处续上 |
| 观影、开会先让路 | 投影开机、日历会议进行中 | 暂停；结束后按快照恢复 | HA 日历可直接作为条件 |
| 动口不动手 | 语音助手 / 手机快捷指令 → webhook | 调 `/api/hiby_am/play` 点歌、播歌手 | 小爱、Siri 快捷指令、HA 语音助手均可 |
| 作息节律 | 起床闹钟 / 就寝时间 | 早晨低声起播指定歌单；深夜仍在放则提醒或暂停 | 音量别压太低，见下方注意 |

### 写自动化前先定三条原则

1. **状态与意图分开**：桥接只回答「现在是否在播」，而规则真正关心的是「用户想不想听」。用 `input_boolean` 记录意图或待恢复标记，场景只读写标记，再落地成 `play/pause`，就不会出现「刚手动暂停，一解锁又被唤起」的拉扯。
2. **恢复之前先快照**：只有暂停前确实在 `playing`，才写入恢复标记；结束时按标记有条件恢复，不要无条件 `play`。另外 Apple Music 从停止到出声约需 3–6 秒，自动化里别急着判失败（面板的启动补偿逻辑同理）。
3. **给音量设下限**：R4 走 3.5mm 接有源音箱时，系统音量过低（实测约 13/100 以下）音箱可能无声或进入待机保护；自动化设音量建议不低于 15–20，夜里想更轻，优先调音箱自身旋钮。

### 触发信号从哪来

HA Companion App（手机 / Mac 的活跃、Wi-Fi、位置传感器）、路由器或蓝牙在场检测、门磁 / 人体存在 / 灯光场景、HA 日历、闹钟与时间、语音助手 webhook——都是现成的触发源。下面 YAML 里的 `entity_id` 均为占位，换成你 HA 里实际的实体即可。

### 示例：电脑锁屏暂停，解锁续播

```yaml
input_boolean:
  hiby_resume_on_unlock:
    name: 解锁后恢复 R4 播放

automation:
  - alias: 电脑锁屏 → 暂停 R4
    triggers:
      - trigger: state
        entity_id: binary_sensor.mac_active      # 换成你电脑的活跃传感器
        to: "off"
        for: "00:00:20"                          # 短暂息屏不打断
    conditions:
      - condition: state
        entity_id: sensor.hiby_zhuang_tai        # 需启用配置示例里的可选状态传感器
        state: playing
    actions:
      - action: input_boolean.turn_on
        target:
          entity_id: input_boolean.hiby_resume_on_unlock
      - action: shell_command.hiby_pause

  - alias: 电脑解锁 → 恢复 R4
    triggers:
      - trigger: state
        entity_id: binary_sensor.mac_active
        to: "on"
    conditions:
      - condition: state
        entity_id: input_boolean.hiby_resume_on_unlock
        state: "on"
    actions:
      - action: input_boolean.turn_off
        target:
          entity_id: input_boolean.hiby_resume_on_unlock
      - action: shell_command.hiby_play
```

「解锁 → 直接点播某位歌手 / 某首歌」同理，把恢复动作换成对点歌代理的调用：

```yaml
rest_command:
  hiby_play_artist:
    # artist 取值需 URL 编码；示例为「示例歌手」
    url: "http://192.168.1.10:8123/api/hiby_am/play?mode=artist&artist=%E7%A4%BA%E4%BE%8B%E6%AD%8C%E6%89%8B"
    method: POST
```

> 提醒：`/api/hiby_am/play` 代理与 `/local/*` 同级别、本身无鉴权，webhook 与 `rest_command` 也只适合在可信内网使用；需要外网触发请走带鉴权的反向代理或官方远程访问。`sensor.hiby_zhuang_tai` 来自可选的配置示例，未启用时删掉对应 `conditions` 即可，代价是失去「原本是否在播」的判断。

---

## 目录结构

```
hiby-r4-ha-panel/
├── custom_components/
│   └── hiby_am/
│       ├── __init__.py              # HA 自定义组件：Apple Music 搜索代理 + 点歌转发
│       └── manifest.json
├── www/
│   └── hiby/
│       ├── index.html               # 面板单页（深色玻璃拟态 UI）
│       ├── version.txt              # 版本哨兵文件
│       └── config.example.js        # 复制为 config.js 并填入自己的地址/密钥
├── scripts/
│   └── hiby_http_ctl.py             # 给 shell_command / command_line 用的 CLI
├── dashboards/
│   └── ui-hiby.yaml                 # Lovelace 独立看板（iframe 面板）
├── config-examples/
│   └── configuration.yaml           # 需要合并进 HA configuration.yaml 的片段
├── docs/
│   ├── architecture.svg
│   └── screenshots/                 # 面板截图
├── LICENSE
└── README.md
```

---

## 安装与配置

### 前置条件

- **Home Assistant**：能运行自定义组件与 YAML dashboard（2024+ 均可），HA 与 R4 在同一局域网，HA 能访问 `music.apple.com`。
- **HiBy R4**：Android 12 播放器，已安装并登录 Apple Music（或任何会创建 MediaSession 的播放器）。
- **R4 端桥接 App**：按 [android-media-control-bridge](https://github.com/KikiandK/android-media-control-bridge) 编译安装。面板与组件依赖 `/open`、`/search`、`/psearch`、`/volume?index=`、`/battery` 等端点，上游 `main`（当前 v1.2.6）已全部包含。

### 第一步：在 R4 上配好桥接 App

1. 打开桥接 App，设置一个足够强的 **Bridge Secret**，端口默认 `8765`，保存（会重启服务）。
2. 给 App 开 **通知使用权（Notification access）**：设置 → 通知使用权 → 允许本 App。没有这一步读不到任何 MediaSession，接口会返回 `400 no active session`。
3. 在 R4 的应用管理里允许本 App 自启 / 后台常驻，避免息屏后被系统清理。
4. 在 R4 上播放一首歌，然后在同网段的电脑上验证：

```bash
curl -s http://R4_IP:8765/nowplaying -H 'X-Secret: your-bridge-secret'
curl -s -X POST http://R4_IP:8765/toggle -H 'X-Secret: your-bridge-secret'
```

### 第二步：把文件放进 HA 的 config 目录

把本仓库的以下内容复制到你自己的 HA 配置目录（通常是 `/config`，或容器挂载的宿主机路径）：

```bash
cp -r custom_components/hiby_am   <HA_CONFIG>/custom_components/
cp -r www/hiby                    <HA_CONFIG>/www/
cp    scripts/hiby_http_ctl.py    <HA_CONFIG>/scripts/
cp    dashboards/ui-hiby.yaml     <HA_CONFIG>/ui-hiby.yaml
```

然后把 `www/hiby/config.example.js` 复制为同目录的 `config.js`，填入你的 R4 地址与 secret：

```js
window.HIBY_CONFIG = {
  bridge: 'http://192.168.1.50:8765',   // 改成你的 R4 IP / 主机名 + 端口
  secret: 'your-bridge-secret',         // 与 R4 桥接 App 里设置的一致
};
```

> `config.js` 已在 `.gitignore` 中忽略，不会被提交；发布仓库前请再次确认没有误加。

### 第三步：修改 HA 的 `configuration.yaml`

参考 [`config-examples/configuration.yaml`](config-examples/configuration.yaml)，把需要的片段合并进你自己的 `configuration.yaml`：

```yaml
# 搜索代理 / 点歌转发
hiby_am:
  bridge: http://192.168.1.50:8765
  secret: your-bridge-secret
  storefront: cn

# 注册独立看板（左侧栏出现 Hiby）
lovelace:
  dashboards:
    hiby-music:
      mode: yaml
      title: Hiby
      icon: mdi:music-circle-outline
      show_in_sidebar: true
      filename: ui-hiby.yaml
```

`shell_command`、`command_line` 传感器与音量 `number` 滑块是**可选**的（面板不依赖它们，传感器只用于在 HA 里做自动化或通用控制）。若 HA 进程不继承登录 shell 的 PATH，请把命令里的 `python3` 换成绝对路径（如 `/usr/bin/python3`）。

### 第四步：重启并验证

1. 重启 Home Assistant（改 `configuration.yaml` / 新增自定义组件需要重启）。
2. 打开浏览器访问面板（或点左侧栏的 **Hiby**）：

```
http://HA_IP:8123/local/hiby/index.html?v=20261218
```

3. 验证 HA 代理是否就绪：

```bash
curl -s http://HA_IP:8123/api/hiby_am/health
# {"ok": true, "token_len": 1234, "bridge": "http://R4_IP:8765", "storefront": "cn"}
```

4. 若页面右上角显示「离线」，检查 `config.js` 的地址、secret 以及 R4 防火墙/是否同网段；若提示「无会话」，先在 R4 上手动播放任意一首歌，让 Apple Music 建立会话。

---

## 配置项

| 位置 | 键 | 说明 | 默认值 |
|---|---|---|---|
| `configuration.yaml` | `hiby_am.bridge` | R4 桥接地址，带协议和端口 | `http://hiby-r4.local:8765` |
| `configuration.yaml` | `hiby_am.secret` | 与 R4 桥接 App 一致的 `X-Secret` | `changeme`（启动日志会警告） |
| `configuration.yaml` | `hiby_am.storefront` | Apple Music 商店区域 | `cn` |
| `www/hiby/config.js` | `bridge` | 面板直连的桥接地址 | 无，必须填写 |
| `www/hiby/config.js` | `secret` | 面板直连用的密钥（与上同） | 无，必须填写 |
| `dashboards/ui-hiby.yaml` | `url` 里的 `?v=` | 静态资源版本参数，改文件后建议同步改 | `20261218` |
| `scripts/hiby_http_ctl.py` | 环境变量 `HIBY_BRIDGE` / `HIBY_SECRET` | 覆盖从 `configuration.yaml` 读取的值 | 无 |
| `configuration.yaml` | `command_line` 的 `scan_interval` | 传感器轮询间隔（秒） | 15 |

---

## 接口参考

### R4 桥接（`http://R4_IP:8765`，除 `OPTIONS` 外都要 `X-Secret` 请求头）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/nowplaying` | 当前媒体会话快照（JSON） |
| GET | `/art` | 当前封面，`image/jpeg`；无封面返回 404 |
| GET | `/battery` | 电量快照 `{level, scale, charging, plugged}` |
| GET | `/sessions` | 所有可见会话列表（调试用） |
| POST | `/play` `/pause` `/toggle` `/next` `/prev` | 播放控制 |
| POST | `/seek?ms=<毫秒>` | 绝对位置跳转 |
| POST | `/volup` `/voldown` | 媒体音量 ±1 档 |
| POST | `/volume?index=<0..100>` | 直接设置系统媒体音量（不依赖媒体会话） |
| POST | `/open?url=<深链>` | 用 Intent 打开 URL（如唤起 Apple Music） |
| POST | `/search?q=<关键词>` | `ACTION_MEDIA_PLAY_FROM_SEARCH`（唤起搜索） |
| POST | `/psearch?q=<关键词>` | 同上，由 Apple Music 直接搜索并起播 |

`/nowplaying` 返回示例：

```json
{
  "hasSession": true,
  "clientPackage": "com.apple.android.music",
  "clientLabel": null,
  "isPlaying": true,
  "title": "晚风",
  "artist": "示例歌手",
  "album": "演示专辑",
  "durationMs": 236000,
  "positionMs": 79000,
  "volume": 36,
  "maxVolume": 100,
  "streamVolume": 36,
  "streamMaxVolume": 100
}
```

> `streamVolume / streamMaxVolume` 是桥接的系统音量字段（R4 实测 0..100），面板优先用它，旧版本没有这两个字段时自动退回 `volume/maxVolume`。

### HA 代理（同源，`/api/hiby_am/*`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/hiby_am/search?q=<词>&limit=<1..25>` | 搜索中国区曲库，返回 `{ok, items[], artists[]}` |
| POST | `/api/hiby_am/play` | 点歌/播放，参数见下 |
| GET | `/api/hiby_am/health` | 组件状态与 token 是否就绪 |

`/api/hiby_am/play` 查询参数：

- `mode=psearch`（默认）或 `mode=search`：配 `title`（+ 可选 `artist`）或 `q`；按标题点播，并在 2.5s 后核对实际在播曲目，不符合则用 `标题 歌手` 重试一次；
- `mode=artist`：配 `artist`（或 `q`）；把歌手名交给 Apple Music，一次排好该艺人的连播队列；
- `url=https://music.apple.com/...`：转发到桥接 `/open`，用深链打开（不会自动播放）。

```bash
curl -s -X POST "http://HA_IP:8123/api/hiby_am/play?mode=psearch&title=%E6%99%9A%E9%A3%8E&artist=%E7%A4%BA%E4%BE%8B%E6%AD%8C%E6%89%8B"
```

> 该代理端点没有额外鉴权，和 HA 的 `/local/*` 静态文件同级别：**只适合放在内网使用**，不要直接暴露公网。

---

## 已知限制与排障

| 现象 | 原因与处理 |
|---|---|
| 面板显示「无会话」/ 桥接返回 `400 no active session` | R4 还没授予通知使用权，或后台播放器处于停止状态。去 R4 设置授予通知使用权，再手动播一首。 |
| `401 bad secret` | 三处 secret 必须一致：R4 桥接 App、`configuration.yaml` 的 `hiby_am.secret`、`www/hiby/config.js`。注意 `configuration.yaml` 的 `hiby_am` 段是 CLI 脚本的读取来源。 |
| 点歌失败 / 没反应 | R4 刚重启或 Apple Music 被杀时没有会话。先在 R4 上手动播任意一首，再点歌。 |
| 播放几秒后停了 | 先用 `adb logcat \| grep BridgeHttp` 确认暂停是否有人调用 `/pause` 或 `/toggle`。若桥接没有记录，可能是 R4 收到的媒体按键（机身实体键 / 3.5mm 线控 ADC 误判），与面板无关。 |
| 封面不显示 | 封面以 XHR + `X-Secret` 拉 blob，确认 R4 能提供 `/art`（`curl -o art.jpg ...` 看大小）；无封面时接口返回 404，面板显示占位符。 |
| 歌词一直「暂无歌词」 | 依赖外网 `lrclib.net`，且曲目时长与歌词库匹配；纯音乐、冷门版本或离线时属正常。 |
| 改完文件页面没变化 | HA `/local` 静态资源有强缓存：改 `index.html` 的 `VER` 与 `version.txt`（两者需一致），并给 URL 的 `?v=` 换新值；或强制刷新。 |
| 页面在 HTTPS 下报混合内容 | 面板直连 `http://R4_IP:8765`，若 HA 走 HTTPS 会被浏览器拦截。局域网内用 HTTP 访问 HA，或给桥接加 HTTPS 反向代理。 |

---

## 安全与隐私

- 本仓库**不含**任何个人地址、密钥、令牌或本机路径：示例 IP（`192.168.1.50`）与示例 secret 均为占位符；面板与 HA 配置里的真实值都不入库。
- `www/hiby/config.js` 被 `.gitignore` 忽略。注意：面板是纯前端页面，任何能打开页面的人都能在浏览器里看到 `config.js` 里的 secret——这等同于局域网内可直接控制 R4，请只在可信内网使用。
- Apple Music developer token 是组件在运行时从 Apple 公共网页临时抓取并仅存内存，不写盘、不入库；接口属于非官方用法，随时可能变化。
- 不要把 R4 桥接端口（8765）映射到公网。需要远程访问时，走 VPN 或带鉴权的 HTTPS 反向代理。
- README 截图由本地 mock 服务生成（虚构歌曲与数据），不包含真实设备、IP 与播放记录。

---

## 第三方与许可

- 配套 R4 桥接 App：[android-media-control-bridge](https://github.com/KikiandK/android-media-control-bridge)，GPL-3.0。
- 歌词数据：[LRCLIB](https://lrclib.net/)。
- Apple Music 目录接口与 developer token 属于 Apple 的非公开用法，仅用于个人自用的局域网控制面板，与 Apple 官方无关。
- 本仓库代码：MIT License（见 [LICENSE](LICENSE)）。

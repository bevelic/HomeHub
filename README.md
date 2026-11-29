# Homehub · 无界

[![CI](https://github.com/astralwaveorg/HomeHub/actions/workflows/ci.yml/badge.svg)](https://github.com/astralwaveorg/HomeHub/actions/workflows/ci.yml)

个人艺术门户与服务导航。原生 HTML/CSS/JavaScript + Python 标准库 HTTP 服务 + SQLite；
**无前端构建工具、无外部字体/CDN、无运行时第三方包**——一个 `python` 就能跑起来。

- **门户首页** `/`：氛围入口，背景音乐、静谧模式、置顶服务。
- **星图导航** `/nav`：全部服务入口，分类、搜索（名称/说明/别名）、收藏、网格/列表视图。
- **星轨观测** `/monitor`：登录后可用的系统观测台，实时指标、历史图表、容器详情、服务探活。
- **星港舰队** `/vps`：登录后可用的 VPS 监控台，舰队总览卡片与单机详情（CPU / 内存 / 网络 / 存储图表），由管理后台统一配置。
- **管理后台** `/admin`：服务与分类管理、站点设置、账户与备份、目录热加载。

新安装提供通用分类，导航默认留空，可在管理后台添加入口或导入目录。每张卡片按地址类型显示 **内**（家庭 LAN）/ **IP**（其它直连地址）/ **公**（公网域名）徽标，依赖飞牛桌面的应用显示「飞牛启动」说明。

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [配置](#配置)
- [生产部署](#生产部署)
- [目录数据管理](#目录数据管理)
- [账户与密码](#账户与密码)
- [背景音乐](#背景音乐)
- [图标系统](#图标系统)
- [备份与恢复](#备份与恢复)
- [开发与测试](#开发与测试)
- [发布工程](#发布工程)
- [项目结构](#项目结构)
- [安全模型](#安全模型)
- [许可证](#许可证)

## 功能特性

- **五页面结构**：门户、星图导航、星轨观测、星港舰队、管理后台；站内用 History API 无刷新切换，外部服务在新标签页打开。
- **导航体验**：可配置分类、全文搜索、收藏（登录后云端同步，未登录走浏览器本地偏好）、网格/列表切换、地址类型筛选、手机端三列紧凑布局。
- **多账户**：管理员 + 成员账户；登录后的收藏、显示名称、音乐偏好（自动播放/音量/静音）按账户保存在服务端。
- **背景音乐**：默认内置 48 秒自制合成氛围音「无界」；支持上传 MP3/OGG/WAV/M4A/OPUS（≤25 MiB）或填 HTTPS 音源；带内容版本号的播放地址避免缓存；尊重浏览器自动播放策略。
- **图标系统**：每个入口可用内置符号、官方品牌图标（随仓库分发）、上传图片或远程抓取并缓存到本站；内容哈希去重，SSRF/路径防护齐全。
- **目录热加载**：NAS 侧放置可选的 `data/seed.json` 覆盖文件即可增补服务，保存后约 1 秒自动生效，不必重新构建镜像。
- **星轨观测**：随镜像附带的 `collector` 采集器每 5 秒读取 /proc、挂载的 /sys、只读卷 statfs 与本机 Docker socket，并按 `data/collector/devices.json` 声明的清单经专用 SSH 密钥拉取局域网其它设备（Mac mini、OpenWrt 路由器）；门户验证登录后代理其快照与历史接口，页面按设备类型切换展示。
- **星港舰队**：管理后台「VPS 监控」页签可配置任意多台远端服务器（主机 / 端口 / 用户 / SSH 私钥 / 采集间隔，可一键生成密钥对、测试连接）；配置经 compose 内网推送给采集器，采集器以专用密钥每台独立 SSH 轮询 `/proc`（含根分区 df 与连接跟踪），主机密钥首次连接自动记录（TOFU），之后任何变更都会被拒绝。私钥仅存本站数据库与采集器私有目录，不出现在导出备份中。1 小时细粒度留在内存，分钟级归档（系统 14 天、探活 3 天）落在 `data/collector/`，超期自动清理；容器列表来自 Docker 实时发现，新容器零配置出现，探活目标由目录自动同步。
- **安全边界**：Secure/HttpOnly/SameSite=Strict Cookie、CSRF 与 Origin 校验、只读容器根文件系统、drop 全部 capabilities、no-new-privileges、CPU/内存/PID 限额、SQLite WAL；登录口令使用哈希存储，初始密码只落在数据目录且修改后即删除。

## 快速开始

### 方式一：Docker Compose（推荐）

```sh
git clone https://github.com/astralwaveorg/HomeHub.git
cd HomeHub
cp .env.example .env        # 适用本机 HTTP 预览
(umask 077; python3 -c 'import secrets; print("HOMEHUB_COLLECTOR_TOKEN="+secrets.token_hex(32))' >> .env)
chmod 600 .env
docker compose up -d --build
```

启动后访问 `http://127.0.0.1:48080`。Compose 把端口绑定在**仅回环**地址。正式部署时，在 NAS 的 `.env` 中填写对外 HTTPS 源（含非标准端口），并把 `HOMEHUB_COOKIE_SECURE` 设为 `true`。

从旧版本升级时，保留已有的 `.env`；仅在尚无 `HOMEHUB_COLLECTOR_TOKEN` 时执行上面的生成命令。公开首页和导航可从分享域名打开；登录和观测请使用 `HOMEHUB_ORIGIN`。

### 方式二：直接运行（开发/预览）

要求 Python ≥ 3.12，无任何第三方包：

```sh
HOMEHUB_DATA="$(mktemp -d)" \
HOMEHUB_BIND=127.0.0.1 HOMEHUB_PORT=8080 \
HOMEHUB_ORIGIN=http://127.0.0.1:8080 HOMEHUB_COOKIE_SECURE=false \
python3 app.py
```

### 首次登录

首次启动时，服务创建管理员账户（默认 **`admin`**，可用 `HOMEHUB_ADMIN_USER` 指定），并生成随机初始密码写入数据目录：

```sh
# 容器方式
docker exec homehub python /app/app.py admin-password

# 直接运行方式
python3 app.py admin-password
```

在自己终端里读取即可。**请不要把密码粘贴到聊天、截图或任何会进入版本库的文件。** 登录后请到「管理 → 账户与备份」修改密码（至少 12 字符）；修改后初始密码文件会被删除，其他设备的会话随之失效。

## 配置

全部环境变量及含义见 [`.env.example`](.env.example)，摘要：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HOMEHUB_COLLECTOR_TOKEN` | Compose 必填 | 门户与采集器的共享令牌；每个实例独立生成 |
| `HOMEHUB_ORIGIN` | Compose 必填，直接运行默认为本机 `:8080` | 浏览器登录使用的源（协议、域名、端口），必须与地址栏完全一致 |
| `HOMEHUB_COOKIE_SECURE` | `true` | Secure Cookie；仅 HTTP 本地预览时允许 `false` |
| `HOMEHUB_ADMIN_USER` | `admin` | 仅用于初始化首个管理员，已有账户不受影响 |
| `HOMEHUB_COLLECTOR_PROBE_VIA` | 留空 | 可选的统一探活代理源；留空时按服务地址探测 |
| `HOMEHUB_DATA` | `/data`（容器） | 数据目录：SQLite、初始密码文件、上传的音乐与图标 |
| `HOMEHUB_BIND` / `HOMEHUB_PORT` | `0.0.0.0` / `8080` | 直接运行 `app.py` 时的监听地址/端口 |
| `HOMEHUB_IMAGE` | `homehub-portal:1.8.0` | Compose 镜像标签；发布工具会固定为 `<版本>-<Git commit>` 不可变标签 |

## 生产部署

### 当前实例的部署位置

生产实例跑在一台飞牛 fnOS NAS（`10.0.1.2`）上，布局如下——换成任何能跑 Docker 的 Linux 主机，路径同理：

| 项 | 位置 / 值 |
| --- | --- |
| Compose 项目根 | NAS `/vol1/1000/docker/homehub/`（堆栈目录，不是 Docker 引擎数据目录） |
| 持久化数据 | `<项目根>/data/`：`homehub.db`（SQLite WAL）+ `media/`（音乐与图标库）；属主 `1000:1000`、权限 `700` |
| 应用端口 | **仅回环** `127.0.0.1:48080` → 容器 `8080`；容器只读根、UID/GID 1000、0.75 CPU / 256 MiB / 128 PIDs |
| 正式 HTTPS 入口 | 此实例使用 `https://homehub.stream:8443`。家庭网络直连 NAS，外网需可用 IPv6。登录与管理使用此入口 |
| 分享 HTTPS 入口 | 此实例使用 `https://home4.homehub.stream`。兼容仅 IPv4 的外网，默认 443 经 Cloudflare Tunnel，可浏览公开内容 |
| 反代 | 两个入口均由 OpenResty 转发到 `127.0.0.1:48080`。应用的登录源在 NAS 的 `.env` 配置 |
| 发布备份 | `<项目根>/backups/<UTC时间戳>-<随机>/`（仅存 NAS，含敏感数据，权限 0700） |
| 发布记录 | `<项目根>/releases/current.json`（当前版本、镜像、回滚点） |

正式地址须写全 `:8443`。星图里的家庭站点同样使用各自的正式地址。给仅有 IPv4 的访客分享某个站点时，发送《家庭网站访问手册》里的该站分享地址。

### 标准发布流程（scripts/release.py）

检查并提交代码后，用 `ship` 打包干净提交、推送到 `origin/main`，核对远端提交再部署：

```sh
export HOMEHUB_SSH_HOST=nas
export HOMEHUB_PUBLIC_URL=https://homehub.stream:8443
python3 scripts/release.py ship --dry-run  # 可选，不推送或连接 NAS
python3 scripts/release.py ship
```

NAS 校验 SHA256，锁定发布，构建镜像，然后在 NAS 上备份 SQLite、媒体及旧源码。只有 HomeHub 门户和采集器会重建。发布检查回环入口、正式 HTTPS 入口和采集器；失败时尝试恢复代码和镜像，保留数据库与媒体。

代码回退（保留数据）：

```sh
python3 scripts/release.py rollback --backup <部署时打印的备份名> --dry-run
python3 scripts/release.py rollback --backup <备份名>
```

详细的事务边界、白名单、NAS 前置条件与 GitHub Actions 手动发布通道见 [docs/RELEASING.md](docs/RELEASING.md)。**仓库自带的 `deploy.yml` 默认关闭**：需要在受保护环境、self-hosted runner 与显式开关（`HOMEHUB_DEPLOY_ENABLED=true`）齐备后才会执行，仓库 CI（`ci.yml`）则对每次 push/PR 自动运行。

### 在其它主机部署的要点

1. 准备一个属主为 `1000:1000`（权限 700）的数据目录，挂载为容器的 `/data`。
2. 在反代（OpenResty/Caddy/Nginx）上配置 HTTPS，把对外源反代到应用的回环端口；**`HOMEHUB_ORIGIN` 必须与对外源一致**，否则登录会被跨站防护拒绝。
3. 不要用 HTTP + IP 地址测试浏览器登录——生产 Cookie 是 Secure 的。
4. 备份请使用 SQLite 在线备份 API 或短暂停服后整目录复制；**不要只热复制 `homehub.db` 单文件而忽略 WAL**（详见 [备份与恢复](#备份与恢复)）。

## 目录数据管理

目录 = 分类 + 服务入口，来源有三层，按 `catalog_key` 稳定标识合并：

1. **镜像初始配置** [`seed.json`](seed.json)：只有通用分类和站点初始设置，没有实际入口。
2. **NAS 覆盖文件** `data/seed.json`（可选）：只写要新增/修正的条目即可，保存后约 1 秒热生效；也可在管理后台上传。详见 [docs/catalog.md](docs/catalog.md)。
3. **管理后台的手工编辑**：改名、改地址、排序、置顶、公开/私密、删除。

同步语义是**增量且尊重所有者**：发布时的 `sync-catalog` 只新增缺失的默认项、按 `legacy_names` 完成改名；已有的名称、地址、图标、可见性与**主动删除**（墓碑记录在 `catalog_registry`，防止复活）永不被覆盖。目录迁移保持向后兼容旧镜像；回退代码不会撤销一次成功的目录变更。

新条目约定：`catalog_key` 不可变；依赖 fnOS 启动票据的飞牛应用使用 `launch_mode=fnos`，卡片展示桌面启动指引；数据库/API/数据端口不录入口。

## 账户与密码

- `python /app/app.py add-account <用户名> <密码>` 可添加与管理员同权的成员账户。
- 忘记密码：NAS 管理员执行 `docker exec homehub python /app/app.py reset-password`，为首个管理员生成新随机密码并注销其全部会话（不影响其它账户）。
- 密码只存哈希；初始密码文件在首次改密后删除。

## 背景音乐

默认音源是仓库自带的 48 秒自制合成氛围音「无界」（`ambient.wav`），不是任何商业歌曲录音。上传自定义音源：管理 → 站点设置 → 选择文件（≤25 MiB）或填 HTTPS 地址 → 保存；上传沿用当前自动播放开关，留空音源即关闭。播放地址带内容版本号，替换后不会读到旧缓存；打开页面先尝试自动播放，被浏览器拦截时显示「点击 ▷ 开启音乐」。访客静音/音量偏好本地保留，登录用户的偏好云端保存。

## 图标系统

每张卡片的图标优先级：自定义图标（上传/抓取/库/站内路径）→ 官方默认图标（`static/icons/`，按 `catalog_key` 映射于 `static/icons.js`）→ 内置符号字符。上传与远程抓取有格式验证、1 MiB 限制、SVG 活动/外部内容拒绝与逐跳 SSRF 防护。管理细节见 [docs/icon-management.md](docs/icon-management.md)。

## 备份与恢复

- **页面 JSON 导出**（管理 → 账户与备份）：含分类、导航与站点设置，**不含**账户哈希、会话、音频与图标文件内容；适合迁移导航，不是完整备份。导入失败自动回滚，不破坏现有数据。
- **完整备份**：短暂停服后复制整个 `data/` 目录，或用 SQLite 在线备份 API 备份数据库并另行复制 `media/`。`data/seed.json` 与 `seed.json.bak` 会随发布备份一并带走。
- **不要**只热复制一个正在写入的 `homehub.db` 而忽略 WAL。
- 发布备份含敏感数据，只留在 NAS（权限 0700），不进任何版本库或 CI 产物。

## 开发与测试

```sh
python3 scripts/check.py          # 应用+脚本 unittest、node --check、JSON 目录校验
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s scripts -v
node --check static/app.js
# 可选浏览器验收（需本机 Chrome / Node 22+；只连临时服务，不碰生产）
node scripts/browser-smoke.mjs --url http://127.0.0.1:8080 --screenshots tests/screenshots/local
node scripts/music-smoke.mjs --screenshots tests/screenshots/music-local
node scripts/icon-smoke.mjs --screenshots tests/screenshots/icons-local
# 可选前端格式化
npx --yes prettier@3.6.2 --write static/app.js static/styles.css static/index.html
```

开发约定：分支开发 → 完整检查 → 审查 diff → 提交；改行为必须带回归测试；不随手引入生产 CDN/构建依赖；运行数据、凭据、截图、备份永不进入提交或镜像。`.env`、`data/`、`initial-admin-password`、`tests/screenshots/` 等均已在 [.gitignore](.gitignore) 中忽略——**本仓库不包含任何运行数据**。

## 发布工程

- 版本号在 [`VERSION`](VERSION)，每个发布同步更新 [`CHANGELOG.md`](CHANGELOG.md)。
- 打包只取**已提交**的干净源码（未提交/未跟踪文件会令打包失败），`git archive` 保证同一提交产出字节级一致、SHA256 可校验的产物。
- 发布镜像使用不可变标签 `<版本>-<Git commit>`；已有同标签镜像不重建、按 revision 标签校验。
- 完整事务、回滚、NAS 前置条件与 GitHub 私有发布通道规划见 [docs/RELEASING.md](docs/RELEASING.md)。

## 项目结构

```
├── app.py               # HTTP 服务与全部 API（Python 标准库）
├── catalog.py           # 目录合并/同步/墓碑逻辑
├── collector.py         # 星轨/星港采集器（/proc、/sys、Docker、SSH 设备与 VPS、探活、时序归档）
├── icon_library.py      # 图标上传/抓取/校验/去重
├── seed.json            # 通用分类与站点初始设置
├── compose.yaml         # 生产 Compose（只读根、资源限额、仅回环端口）
├── Dockerfile           # digest 固定的 python:3.12-alpine，内置健康检查
├── .env.example         # 环境变量示例（复制为 .env 使用）
├── static/              # 原生前端（app.js / styles.css / index.html / icons）
├── scripts/             # check / release / deploy_remote / 浏览器冒烟
├── tests/               # unittest 套件 + v1.0.0 目录 fixture
└── docs/                # 发布工程 / 目录热加载 / 图标管理 / 服务盘点
```

## 安全模型

- 会话 Cookie：Secure、HttpOnly、SameSite=Strict；登录、登出、改密即时清理会话。
- 登录要求请求源与 `HOMEHUB_ORIGIN` 一致，其他写接口还校验登录态和 CSRF。观测接口只向登录用户开放；采集器内部的观测和写接口另验共享令牌。
- 容器：只读根、`cap_drop: ALL`、`no-new-privileges`、tmpfs `/tmp`、资源限额、仅回环端口。
- 输入校验：上传类型/大小、图标路径白名单、SSRF 逐跳防护、SQLite 参数化查询。
- 提示：导航页的可见性控制是展示层的；各服务自身的登录与访问控制永远保留。

## 许可证

代码以 [MIT](LICENSE) 许可证开源。内置氛围音「无界」（`ambient.wav`）为作者自制作品，随仓库同许可分发；`static/icons/` 中的服务品牌图标仅用于标识对应服务的导航用途，版权归各自所有者。部署后你上传的音乐、图标与目录数据归你自己所有，不属于本仓库。

## 相关文档

- [CHANGELOG.md](CHANGELOG.md) — 版本历史（当前 1.8.0）
- [docs/RELEASING.md](docs/RELEASING.md) — 发布工程与回滚
- [docs/catalog.md](docs/catalog.md) — 目录与热加载
- [docs/icon-management.md](docs/icon-management.md) — 图标管理
- [docs/service-inventory.md](docs/service-inventory.md) — 服务盘点与目录校准记录

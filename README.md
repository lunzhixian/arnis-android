# Arnis Android

[![Build Arnis Android APK](https://github.com/lunzhixian/arnis-android/actions/workflows/build-arnis-android.yml/badge.svg)](https://github.com/lunzhixian/arnis-android/actions/workflows/build-arnis-android.yml)
[![Build Arnis Linux Desktop](https://github.com/lunzhixian/arnis-android/actions/workflows/build-arnis-linux.yml/badge.svg)](https://github.com/lunzhixian/arnis-android/actions/workflows/build-arnis-linux.yml)

> 在 Minecraft 中生成真实世界城市 🌍 —— **Arnis**（[`louis-e/arnis`](https://github.com/louis-e/arnis)，Apache-2.0）的 Android 移植构建。

本仓库不含 Arnis 源码，只放两样东西：**构建工作流** 和 **Android 适配补丁**。每次构建从上游拉源码（默认 `v3.5.0`），打补丁，用 GitHub Actions 编 APK。

- ✅ Android APK（arm64-v8a）：`.github/workflows/build-arnis-android.yml`
- ✅ Linux 桌面版（AppImage）：`.github/workflows/build-arnis-linux.yml`
- 🔧 适配补丁：`scripts/android_patches.py`（模板 `scripts/templates/android_paths.rs`）

---

## 下载

| 方式 | 说明 |
|------|------|
| **Release** | [Releases](https://github.com/lunzhixian/arnis-android/releases) 里的 `arnis-android-v3.5.0-arm64-v8a.apk`（每个修订单独一个 Release，旧发行版与其中的 APK 不再改动，装最新的即可） |
| **Actions** | [Actions → Build Arnis Android APK](https://github.com/lunzhixian/arnis-android/actions) 最新成功 run 的 Artifact `arnis-android-apk`（30 天） |

APK 是 **debug 签名**（仓库里的 `signing/arnis-debug.p12`，口令 `android`），安装需允许“未知来源”。
签名固定，之后覆盖升级即可，不用卸载。仅 arm64-v8a，Android 8.0+。

> 从 **v3.1.1 或更早** 升级要先卸载一次：那些包是每次构建临时生成密钥签的，签名对不上，
> 系统会拒绝覆盖安装。卸载会删掉 `Android/data/com.louisdev.arnis`，里面是旧版生成的世界，先备份。

## 构建

Actions → **Build Arnis Android APK** → Run workflow：

| 输入 | 默认 | 说明 |
|------|------|------|
| `upstream_ref` | `v3.5.0` | 上游 tag / 分支 / commit |
| `publish_release` | `false` | 构建完是否发 Release |
| `release_tag` | 空 | 留空用 `arnis-android-v<版本>`；**发修订请传一个新的标签**（如 `arnis-android-v3.5.0-r12`）：工作流遇到已存在的同名发行版仍会覆盖附件，本项目约定一个修订一个 Release、不回写旧发行版 |

流程：clone 上游 → 装 JDK 17 / Rust + `aarch64-linux-android` / NDK 29.0.13846066 / build-tools 36 → `cargo install tauri-cli =2.11.2` → 打补丁 → `tauri android init` → 编 APK → 校验 APK 内容 → debug 签名 → 上传。

## Android 适配（`scripts/android_patches.py`）

每个补丁都带精确锚点并断言命中次数：上游一改代码，构建会在“打补丁”这一步直接报出是哪一段没匹配，而不是几十分钟后在一个看不懂的编译错误上失败。

| 问题 | 处理 |
|------|------|
| Tauri 移动端入口在库里 | `main.rs` → `lib.rs`（`#[cfg_attr(mobile, tauri::mobile_entry_point)]`）+ `[lib] crate-type = ["staticlib","cdylib","rlib"]`；`main.rs` 变成 `arnis::run()` 的薄壳 |
| Android 由 JNI 拉起、没有命令行 | 入口里 `#[cfg(target_os = "android")]` 直接 `gui::run_gui()`，绝不进 clap（缺 `--bbox` 会 `exit(2)` 秒退） |
| `dirs` 在 Android 上全返回空（它读 `HOME`，App 进程没有） | 新增 `src/android_paths.rs`：从 `/proc/self/cmdline` 取包名、从 `/proc/self` 属主取用户号，推出 `/data/user/<u>/<pkg>/{files,cache}` 与 `/storage/emulated/<u>/Android/data/<pkg>/files` |
| `rfd` 没有 Android 后端 | 移出 Android 依赖图；`gui_pick_save_directory` 返回明确错误，设置里的输入框就是“选择器” |
| `trash` 没有 Android 后端 | 移出依赖图；删除 One World 改为 `remove_dir_all`（UI 本来就有确认） |
| `mimalloc` 的 initial-exec TLS 对 `dlopen` 的 `.so` 不安全 | Android 用系统分配器，其余平台照旧 |
| 更新检查会指向桌面版发布页 | Android 返回明确错误（前端只记日志） |
| Discord RPC 在沙箱里连不上 | `gui_discord_available()` 返回 false，设置项隐藏 |
| Live 模式要跑 Java 服务端 | `gui_live_start` 直接说明 Android 没有 JVM |
| Arnis 自家 Overpass 会对某些网络 403/429 | Android 的 `overpass_urls()` 在它后面追加公共镜像（`overpass.openstreetmap.fr`、`overpass.private.coffee`、`maps.mail.ru`、`overpass.kumi.systems`、`overpass-api.de`，按国内直连实测顺序排）；每次生成先用小查询并行探测，能应答的排前面；探测一个都不应答时不再直接报错，而是按列表逐个尝试（每台 45 秒），只有所有主机都没送回任何响应体才报「无法连接 OSM 数据源」。瑞士区域镜像 `overpass.osm.ch` 已移除：它只含瑞士数据，探测却会以 HTTP 200 空数组应答，排到第一位时会让国内生成出只有地形的空世界。「真实查询成功但要素为 0」仍按原逻辑接受（该区域确实没映射） |
| Android 上从 Rust 发起的 HTTPS 全部失败（证书校验） | reqwest 的 rustls 后端默认走 `rustls-platform-verifier`，它在 Android 上要调用 JVM 类 `org.rustls.platformverifier.CertificateVerifier`（属于单独的 Gradle 组件，本项目没打包），所以手机上的 Overpass 探测一个镜像都答不上来、生成报「无法连接 OSM 数据源」，而 WebView 里的高德瓦片正常。现新增 `src/android_tls.rs`，把 Mozilla 根证书（`src/android-roots.pem`，114 张）随包打进 `.so`，所有 `reqwest` 客户端构造统一经 `crate::android_tls::blocking_builder()`，Android 上调用 `tls_certs_only()` 让 rustls-webpki 在进程内校验；桌面端该包装是恒等函数 |
| 缓存/临时目录 | `user_cache_dir()`、Bedrock staging 在 `dirs::cache_dir()` 为空时回退到 App 自己的 cache |
| 资源加载 | 编译期把 `frontendDist` 嵌入 `.so`，另外把同一份文件复制进 `assets/` 作第二条路 |
| 没有 logcat 也能查 | 启动步骤和 panic 写进 `arnis-boot.log` |
| 手机上轻点矩形工具会画出零面积选区，点「开始生成」报 `Failed to parse bounding box: Invalid LLBBox: min_lng … >= max_lng …` | `bbox.js` 拒绝 6 位小数下宽或高为 0 的选区并提示「选区太小，请拖拽出一个更大的区域」，不再显示「选择已确认」；`main.js` 手动输入坐标也要求最小纬度 < 最大纬度、最小经度 < 最大经度（`locales/zh-CN.json` 增加对应中文提示） |
| 默认 OSM 底图在国内网络慢/打不开 | 新增「高德地图」「高德卫星」主题并设为默认；高德瓦片是 GCJ-02，图层按地图中心偏移量自动纠偏，选区和坐标仍为 WGS-84；主题选择里可随时切回 Standard（OSM） |
| 生成时长时间停在 0%–1% | 瓦片归档索引超时缩到 12 秒；Overpass 先并行探测可用镜像再下载，单台超时 90 秒、换源间隔 1–2 秒；每换一个源进度条从 1% 推进到 5%，状态栏显示「Checking OSM data sources...」「Downloading data from source n/m (主机名)...」；全部不通时直接报错（中文提示）而不是逐台等待；`gui_start_generation` 被拒绝时把原因显示出来 |
| 进度条颜色在浅色主题下看不清（浅灰轨道 + 绿条 + 白字） | 进度区改成独立深色卡片（深色轨道 `#121418` + 亮黄渐变进度 `#ffc93c→#ff9f1c` + 白色状态文字），浅色/深色主题下都是高对比；新增阶段徽章（下载数据 / 处理数据 / 生成区域 / 生成地面 / 保存世界 / 收尾 / 完成 / 出错）、右上大号百分比、进度条上的阶段刻度、底部「已用时间 + 预计剩余 + 数据源/步骤」；常见阶段文案按界面语言本地化（中文见 `zh-CN.json` 的 `progress_*`） |
| 进度面板在手机上太窄（右侧栏只有约 130px），看不到下载了多少、速度多少、生成到第几块 | 手机竖屏（≤640px）运行时进度面板改为固定底部、接近全宽的卡片（两侧 8px，字号与进度条加大），完成/出错也保留到下次开始；进度事件附带 `meta` 计数：下载显示「已下载 / 总大小 / 速度（MB/s）」，生成区域显示「已生成 x / y 块 + 块/秒」，顺序路径显示「已处理 x / y 个元素 + 个/秒」，生成地面显示「x / y 列 + 列/秒」，保存世界（Java / Bedrock）显示「x / y 个区域 / 区块 + 每秒」；Overpass 下载改为流式读取并上报真实字节数与速度，瓦片归档按每个 tile 的存储大小计数 |
| 手机整页过小、进度面板横屏不铺满、下载总量未知时少一格 | 窗口 ≤640px 时地图与控制区改为上下排布、各占满宽度（经典布局），map-first 的控制卡片在手机上移到顶部并铺满宽度；进度面板在窄屏或矮窗口（≤520px，覆盖横屏手机）都固定底部、全宽、大字号（百分比 2.5em、进度条 30px、计数卡 1.2em 并随屏宽缩放）；下载阶段「已下载」标签带本段百分比，服务器没给长度时「总大小」写「未知」，结束后回填实际大小；三格计数时速度格加宽，所有文字在各视口下不被省略号截断 |
| 手机「Map first」下地图搜索框点不进去、打不了字；窄屏下搜索框比地图宽、放大镜按钮被裁 | 根因是主页面底部居中的版权页脚胶囊（`body.map-first .footer`，`z-index: 5`）压在地图 iframe 上，而 iframe 里的搜索框（`#search-container`）停在左下角并铺满宽度，两者重叠后点按命中的是页脚链接，输入框拿不到焦点；宽度 ≤1020px 或高度 ≤520px 时隐藏 map-first 的页脚胶囊，≤640px 时搜索框左右各留 8px 并让输入框弹性伸缩，搜索框不再超出地图宽度 |
| 点「开始生成」后一直停在 0% / Starting... | 准备阶段会为新 Java 世界同步调用 Nominatim 反向地理编码（把地名写进世界名），手机网络下可能长时间不返回，而它排在第一条进度事件之前，界面就只能停在 Starting；安卓版现跳过这次地名请求，后台一开始就发「正在准备世界…」进度事件，并把生成各阶段记入 `arnis-boot.log`（`gen:` 行）便于排查 |
| 生成完成后文件在哪、要不要自己去 `Android/data` 里翻 | 完成事件（`Done!`）现在带上保存路径与世界格式（`meta.saved`：路径、格式名、是否为文件夹），进度卡片在「完成」状态下显示「已保存到 · Bedrock 存档（.mcworld）」之类的标题、完整路径（自动换行、可长按整段选择）和「复制路径」按钮；`gui.rs` 在 Java / Bedrock / Luanti / Hytale 的全部完成出口通过 `emit_saved_progress()` 上报，下一次开始生成时清除 |
| 第二次生成完成后弹「加入 Arnis Discord」对话框 | 上游在会话内第二个世界完成后弹 Discord 邀请弹窗（`main.js` 的 `noteGenerationDone()`），在手机上正好盖住刚显示保存路径的进度卡片；安卓版该函数直接返回，不再弹窗。弹窗的 DOM 与关闭逻辑保留在原地（没有别的入口会打开它），设置里的「Discord 状态」开关是另一项功能，不受影响 |

## 文件都在哪

| 内容 | 路径 |
|------|------|
| Java 存档 | `/storage/emulated/0/Android/data/com.louisdev.arnis/files/java-saves` |
| Bedrock `.mcworld` | `…/files/bedrock` |
| Luanti / Hytale | `…/files/luanti`、`…/files/hytale` |
| 缓存 | `/data/user/0/com.louisdev.arnis/cache`（系统可清） |
| 启动日志 | `…/files/arnis-boot.log`（启动、崩溃，以及生成阶段 `gen:` 记录） |

`…/files` 就是 `Android/data/com.louisdev.arnis/files`。这些目录不需要任何权限，数据线或支持 `Android/data` 的文件管理器都能看到。

## 已知限制

- **Java 存档手机上的 Minecraft 打不开**：Android 版 Minecraft 是 Bedrock。Java 存档只能当作“导出格式”，生成后自己拷到电脑。
- **Live 模式不可用**：需要 Java 运行时，Android 没有。
- **不能弹文件夹选择器**：设置里直接填路径（默认值已经是可写目录）。
- **数据源在海外**：底图默认高德（国内直连可用，实测约 0.1 秒）；生成用的 OSM 数据走 Overpass 镜像（国内可用的有 `openstreetmap.fr`、`maps.mail.ru`、`private.coffee` 等，探活后自动排在前面），Overture / 高程 / WorldCover 走海外 S3（国内实测 1–2 秒可下）；网络受限时会在检查数据源后报错，换网络或代理后重试。
- **瓦片归档索引国内不可达**：`tiles.arnisproject.com` 返回 403，应用会等 12 秒超时后改走 Overpass，每次生成多等约 12 秒，属正常回退。
- **地图搜索与 OSM 主题底图国内不可用**：搜索框查 `nominatim.openstreetmap.org`、OSM 主题拉 `tile.openstreetmap.org`，国内直连均超时（连续三次实测 8 秒无响应）；用默认高德底图拖拽选区或手动填坐标即可。
- **不再包含瑞士区域镜像**：`overpass.osm.ch` 只有瑞士数据，探活却会应答并把零结果当成功，曾被排在第一位导致国内生成出没有建筑和道路的空世界，现已从镜像列表移除。
- **手机性能有限**：真实世界生成很吃内存和 CPU，选区要小、别开满所有细节。
- 只有 arm64-v8a；debug 签名。

## 改上游版本

锚点写在 `scripts/android_patches.py` 里。上游升版本时改 `EXPECTED_VERSION` 并逐个确认锚点；有锚点不匹配时构建会在打补丁那一步打印出原文，照着改即可。

## 许可

补丁与工作流遵循上游 [Apache License 2.0](https://github.com/louis-e/arnis/blob/main/LICENSE)。

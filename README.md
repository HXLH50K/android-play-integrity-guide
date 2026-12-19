# Android Play Integrity 实战与多设备 Keybox 维护指南

> 适用环境：Android 13–17（已测 Android 17 / KernelSU / Zygisk Next），侧重纯开源、低冲突、长期可维护方案。所有维护操作均已封装为**电脑端一键 ADB 工具**，无需在手机端手敲命令。

---

## 1. 电脑端一键工具（快速上手）

### 运行前提
- **电脑端**：Python 3.8+（仅使用标准库，零第三方依赖）、`adb`（Android Platform-Tools，在 `PATH` 或标准 SDK 目录内即可自动识别）。
- **手机端**：开启 USB 调试，并在 KernelSU / APatch / Magisk 管理器中为 **Shell (`com.android.shell`, uid 2000)** 授予 Root 权限。

### 内置预检
每次执行会自动检查以下条件并给出明确提示：
- 是否存在 `adb`（`PATH` 未配置时自动回退检测常见 Android SDK 路径）；
- 设备连接状态（未连接、`unauthorized` 未点击授权、`offline` 等）；
- **多 ADB 设备**：检测到多台已连接手机时，交互模式弹出编号列表选择，命令行/非交互模式提示通过 `-s <serial>` 指定；
- **ADB Shell Root**：自动适配 `adb root`、`su -c`、`su 0`，未授权时直接提示去 Root 管理器授权；
- 推送脚本自动转为 Unix `LF` 换行，写入 `keybox.xml` 前强制校验 XML 与 PEM 证书/私钥完整并通过同目录临时文件原子替换（自动识别 `TEESimulator-RS` 与 `OhMyKeymint` 路径并保留 SELinux 上下文）。

### 一键执行方式

- **Windows 双击 / 交互菜单**：直接双击根目录 [run.bat](./run.bat)（或在终端执行 `.\run.bat`），macOS / Linux 执行 `./run.sh`。
- **常用子命令**（Windows 用 `.\run.bat`，macOS / Linux 用 `./run.sh`）：

| 命令 | 说明 |
| --- | --- |
| `.\run.bat doctor` | 体检 ADB / Root / 模块冲突 / `target.txt` / Root 代理路由 / Keybox 证书剩余天数 |
| `.\run.bat setup` | 一键基础配置：部署 `root_tun_route` + 补齐 `target.txt` 核心项 + 刷新 PIF（可附 `--keybox <路径>`） |
| `.\run.bat tun-route` | 一键部署、立即启动并验证 `root_tun_route.sh`（卸载加 `--remove`） |
| `.\run.bat update-pif` | 一键开启 PIF 安全补丁同步并拉取最新 Canary `pif.prop` |
| `.\run.bat issue-rkp --out .local\keybox.xml` | 在可签发旧机上签发私有 RKP Keybox 并安装（加 `--upload` 可同步传 WebDAV） |
| `.\run.bat install-keybox <path>` | 校验并原子安装本地 `keybox.xml`，默认联动热刷新 GMS 缓存 |
| `.\run.bat sync-usb` | **双机 USB 直连同步**：同时连接旧机与新机时一键复制 Keybox（加 `--provision` 先签发再同步） |
| `.\run.bat webdav --action pull` | WebDAV 同步与模块部署（支持 `pull` / `push` / `deploy-issuer` / `deploy-consumer` / `build-zip`） |
| `.\run.bat reload-gms` | 清理 `persistent_keys` 与 GMS DroidGuard 缓存（`dg.db*` + `app_dg_cache/*`）并重启 GMS / Play 商店 |

> 多设备快捷指定示例：`.\run.bat -s <序列号> doctor`；双机直连示例：`.\run.bat sync-usb --from <旧机> --to <新机> --provision`。

### 目录结构

```text
.
├── run.bat / run.sh                 # 电脑端一键入口（双击进菜单 / 支持 CLI 子命令）
├── module/                          # 通用 Magisk / KernelSU / APatch 无感 WebDAV 同步模块源码
│   ├── module.prop                  # 模块元信息（同步结果动态回显到 description）
│   ├── service.sh / action.sh       # 后台 6h 轻轮询守护 + 管理器原生「操作」按钮
│   ├── sync.sh                      # 签发/拉取核心脚本（XML 校验 + 原子替换）
│   └── webroot/index.html           # 极简离线 WebUI（手机键盘直接填 WebDAV 配置与看日志）
├── scripts/
│   ├── pi_tool.py                   # 电脑端主工具（Python 3 标准库，零外部依赖）
│   ├── keybox_sync.conf.example     # WebDAV 配置模板（复制到根目录 keybox_sync.conf 使用）
│   └── device/
│       └── root_tun_route.sh        # Root 流量走 v2rayNG tun0 策略路由守护
└── tests/test_pi_tool.py            # 核心检查与模块打包单元测试
```

---

## 2. 推荐模块栈与从 0 开始搭建

### 核心组合（职责单一、不互相覆盖）

| 角色 | 推荐模块 | 说明 |
| --- | --- | --- |
| Root | KernelSU / ReSukiSU / APatch | 二选一，勿混装 |
| Zygisk | [Zygisk Next](https://github.com/Dr-TSNG/ZygiskNext) 或 ReZygisk | 供 PIF / HMA 注入 |
| TEE 模拟后端（二选一） | [TEESimulator-RS](https://github.com/Enginex0/TEESimulator-RS) 或 [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) | 只装一个；**不要**再装原版 TrickyStore 或混装 |
| 指纹与 Prop 伪装 | [Play Integrity Fix [INJECT]](https://github.com/KOWX712/PlayIntegrityFix/tree/inject_s) | `inject-s` 分支（`pif.prop`），负责 GMS/Play 商店伪装与安全补丁同步 |
| RKP 签发与辅助 | [Duck ToolBox Lite](https://github.com/eltavine/Duck-ToolBox) | MIT 开源、无多余 Zygisk 注入；提供本机 Device RKP 签发（仅签发机必需） |

> **避坑：不建议同时使用 `TA_enhanced`（Tricky Addon Enhanced）**
> 1. 其 `prop.sh` 使用 `resetprop-rs -w sys.boot_completed 0` 会开机永久卡死（语义与 Magisk `resetprop` 相反）；
> 2. 开启 `security_patch.auto_update` 会与 PIF 的 `pif_auto_security_patch` 互相覆盖 `security_patch.txt`；
> 3. 内置公开 Keybox 源常过期或为空，但界面仍会显示旧源名称误导排查。

### 从 0 配置步骤

1. **刷入基础模块并重启**：安装 `Zygisk Next` → `TEESimulator-RS`（或 `OhMyKeymint`）→ `Play Integrity Fix [INJECT]` →（旧签发机加装）`Duck ToolBox Lite`，重启并在 Root 管理器中为 **Shell** 授权。
2. **PIF WebUI 开关核对**：开启 `spoofBuild=true`、`spoofProps=true`、`spoofVendingBuild=true`；**关闭** `spoofProvider=false`（使用 TEE 后端时必关）、`spoofVendingSdk=false`；官方 `releasekey` ROM 关闭 `spoofSignature=false`。
3. **电脑一键基础配置**（开启手机 v2rayNG 后连接数据线）：
   ```powershell
   .\run.bat setup
   ```
   将自动完成：部署并激活 `root_tun_route.sh` → 无损补齐 `/data/adb/tricky_store/target.txt` 核心项（`com.google.android.gms!`、`com.google.android.gsf!`、`com.android.vending!`、`gr.nikolasspyr.integritycheck`）→ 开启 PIF 安全补丁同步并拉取最新 Canary `pif.prop`。
4. **写入有效 `keybox.xml` 并热刷新**（获取方式见第 4 节）：
   ```powershell
   .\run.bat install-keybox <本地keybox.xml路径>
   ```
5. **体检与验证**：执行 `.\run.bat doctor` 确认无告警后，在手机端用 Play Integrity API Checker 验证 `BASIC / DEVICE / STRONG`。

---

## 3. 解决 Root 模块联网问题（不破坏分应用代理）

### 为什么会失败
使用 v2rayNG 分应用**白名单模式**（仅代理勾选 App，QQ/微信等国内应用不进 `tun0`）时，系统 `uid 0`（root）不在 `tun0` 的 `ip rule` 白名单中，导致所有 Root 脚本/二进制（`autopif.sh`、`duckd`、`curl`）直连 GitHub / Google 超时或被重置。

### 为什么不建议开 v2rayNG Root 模式
- **白名单模式 + Root 模式**：`uid 0` 仍不会被代理，且 v2rayNG 会强制劫持全机 53 端口 DNS 进内核，容易影响未勾选国内 App 的 DNS 解析。
- **绕过/全局模式 + Root 模式**：容易把未手动排除的国内 App 送进代理，且 App 异常被杀时残留 `iptables` 规则会导致整机断网。

### 推荐方案：`service.d` 单条策略路由守护（零副作用）

原理：Android `netd` 会在普通 `connect()` 时打默认网口 mark，但不会打 `0x10000`（`explicitlySelected`）和 `0x20000`（`protectedFromVpn`）。在 `tun0` 存在时添加优先级 `13001` 规则：

```sh
/system/bin/ip rule add priority 13001 from all fwmark 0x0/0x30000 iif lo uidrange 0-0 lookup <tun0_table>
```

效果：
- 仅作用于 `uid 0` 未显式指定网口的流量 → 所有 Root 脚本与二进制（`curl` / `duckd` / `autopif.sh`）**无需代理参数**无缝走 `tun0`；
- 非 root 应用（QQ/微信等）完全不匹配 `uidrange 0-0`，**100% 直连**；
- `netd` 代表国内应用发出的显式 DNS 查询带 `0x10000/0x20000` 标记，局域网段也不在 `table tun0` 内，**均不受影响**；
- 监听 `ip monitor link`（空闲零 CPU），关闭 v2rayNG 后自动删除规则并回退直连，不会断网。

**一键部署 / 卸载**：
```powershell
.\run.bat tun-route          # 自动推送 scripts/device/root_tun_route.sh 至 /data/adb/service.d/ 并立即激活验证
.\run.bat tun-route --remove # 停止守护、清理规则 13001 并删除脚本
```

> **KernelSU 踩坑提示**：KSU 执行 `service.d` 默认使用 `ASH_STANDALONE=1 busybox sh`，其内置 `ip` 不支持 `monitor`/`uidrange`，[scripts/device/root_tun_route.sh](./scripts/device/root_tun_route.sh) 内已写死 `/system/bin/ip` 与 `/system/bin/getprop`，且后台 PID 通过外部 `$!` 记录。

---

## 4. 分场景方案：只有新机（如小米 17）vs 有可用旧机（如小米 14）

先区分两个常被混淆的概念：
- **使用（消费）`keybox.xml`：不挑芯片**。RKP 证书链仅绑定公钥哈希（不含序列号/IMEI/机型），且 `TEESimulator-RS` / `OhMyKeymint` 在用户态拦截 Keystore2，因此**高通、联发科（天玑）、Tensor、Exynos 等任意已 Root 机型均可直接导入使用**同一份 `keybox.xml`。
- **本机自签私有 RKP Keybox：严格受芯片代际与 KeyMint TA 固件补丁限制**。

### 代表性 SoC 代际分界速查

| 平台 / 代表性 SoC | 能否**使用** Keybox | 能否**本机自签** RKP | 分界线与说明 |
| --- | --- | --- | --- |
| **高通 骁龙 8 Gen 1 / 8+ Gen 1 / 8 Gen 2**<br>（SM8450 / SM8475 / SM8550） | 可以 | **大多可用**（视固件补丁） | 可走 `CSR_V2` 或 PureSoft `HBK=0` 传统 `V1 AIDL` / `v1-native` 路径（更早如 SM8250 等无 RKP/CSR_V2 多不支持） |
| **高通 骁龙 8 Gen 3 / 7+ Gen 3**<br>（SM8650 / SM7675，如小米 14） | 可以 | **关键分界代：看 TA 固件** | **可用/不可用分界线**：未合入高通新版 TA 补丁的固件（如实测小米 14）可走 `CSR_V2` 稳定签发；已打补丁的新版 ROM（如部分一加 SM8650/SM7675）会报 TA `-18` 被拒 |
| **高通 骁龙 8 Elite / 8 Elite Gen 5**<br>（SM8750 / SM8850，如小米 17 系列） | 可以 | **不可用** | 新平台固件已封堵软件公钥 `CSR_V2`（典型报错 `-18` 或 `invalid payload length`），且 KeyMint v3+ 已移除旧 V1 路径 |
| **联发科 天玑系列**<br>（天玑 8300 / 9200 / 9300 / 9400 / 9500 等） | 可以 | **常规工具不可用 / 实验性** | 无高通 `/dev/smcinvoke` 接口；`Duck ToolBox` 仅含针对极少数零 `HBK` 固件的实验性 `V1 AIDL` 适配（实机通用性未验证），个别机型虽存在早期引导链 TEE 漏洞但门槛极高，建议当作**消费机**使用 |
| **Google Tensor / 三星 Exynos / 其它非高通** | 可以 | **不可用** | 无高通 KeyMint TA 接口，无法用 `Duck ToolBox` 本机签发，作为**消费机**直接导入现成 `keybox.xml` 即可 |

> **实测为准**：同代高通机型因厂商 TA 固件补丁版本不同结果会有差异，装好 Duck ToolBox Lite 后直接执行 `.\run.bat issue-rkp` 即可确认本机是否可签发。

### 场景 A：手头有可自签 RKP 的旧设备（如未打补丁的 SM8650 / SM8550）—— 最优解

将旧设备作为**个人私有 RKP 签发机**（有效期约 14 天，不与全网共享，几乎无吊销风险）：
- **双机同时插电脑（最快捷）**：
  ```powershell
  .\run.bat sync-usb --provision
  ```
  电脑会先检查两台设备连接与 Root，引导选择源机（旧机）与目标机（新机），在源机签发新 RKP、校验 XML 后原子同步至目标机并自动热刷新 GMS。
- **单机轮流连接**：
  1. 连接旧机执行 `.\run.bat issue-rkp --out .local\keybox.xml`（本地 `.local/` 已被 `.gitignore` 忽略）；
  2. 换连新机执行 `.\run.bat install-keybox .local\keybox.xml`。

> 经验提醒：Google RKP 后端对单台设备 30 天内签发次数有限额，正常每 11–13 天签发一次即可，不要频繁重复测试签发。

### 场景 B：只有无法自签的机型（如骁龙 8 Elite / 8 Elite Gen 5、天玑、Tensor 等）

1. **公开未吊销 RKP 池（最省事，适合日常追求三绿）**
   - 推荐将底层后端换为 [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) + [omk-keybox-updater](https://github.com/D3SOX/microg-play-store-workarounds/tree/master/modules/omk-keybox-updater)：自动拉取公开源、校验 Google 根证书/有效期/CRL 并提供到期前提醒。
   - 若继续使用 `TEESimulator-RS`，获取到未吊销的 `keybox.xml` 后直接用 `.\run.bat install-keybox <文件>` 原子热替换即可。
   - 缺点：公开 RKP 有效期短（~12 天）且随时可能被 Google 吊销。
2. **找朋友/备用旧机提供个人小范围私有 RKP**
   - 任意一台支持 `Duck ToolBox` Device RKP 的闲置旧机即可作为长期私有签发源。
3. **只保 `MEETS_BASIC_INTEGRITY`（零维护）**
   - 若不依赖 Google Wallet 或强制要求 Device/Strong 的银行 App，只需将 `com.google.android.gms` / `com.android.vending` / `com.google.android.gsf` 从 `target.txt` 移除（或禁用 TEE 后端），即可稳定通过 `BASIC`。

---

## 5. 后续维护与常见排障

### 周期维护清单

| 项目 | 周期 | 电脑端一键命令 |
| --- | --- | --- |
| 检查状态与证书剩余天数 | 随时 | `.\run.bat doctor` |
| 本机私有 RKP Keybox | 每 11–13 天（证书约 14 天过期） | `.\run.bat sync-usb --provision` 或 WebDAV 自动同步 |
| PIF Canary 指纹 & 安全补丁 | 每 ~1 个月（或上一版指纹失效时） | `.\run.bat update-pif` |
| 替换 Keybox 后清理残留缓存 | 切换失效/吊销 Keybox 时 | `.\run.bat reload-gms`（`install-keybox` 默认已自动执行） |

### 常见坑位速查

- **`Play Integrity API Checker` 报 `INTERNAL_ERROR (-100)`**：常见于只删了 `app_dg_cache/*` 但未同时删除 `databases/dg.db*`，导致 DroidGuard 报 `VM key ... not found in the cache`。直接运行 `.\run.bat reload-gms` 即可一次性清理并恢复。
- **`Duck ToolBox Lite` 显示 `0 targets`**：因 `TEESimulator-RS` 使用模块 ID `tricky_store` 且 `versionCode >= 246`，Duck ToolBox 会按上游新版 TrickyStore 的 `config.ini` 读取；实际 `TEESimulator-RS` 仍正常读取 `target.txt`，不影响使用。
- **突然掉三红**：先跑 `.\run.bat doctor` 检查两项——`keybox.xml` 是否过期或进了 [Google CRL](https://android.googleapis.com/attestation/status)；`pif.prop` 指纹是否过期。

---

## 6. 多设备 Keybox 同步与全自动分发

个人拥有 2–5 台设备时，按使用习惯二选一：

| 方案 | 优点 | 缺点 / 注意 | 推荐场景 |
| --- | --- | --- | --- |
| **电脑端 USB 直连** (`sync-usb`) | 零服务器、零云端、无需手机存凭据，插线一键完成 | 需要设备连电脑 | 定期插线同步 2–3 台设备 |
| **WebDAV 自动分发**（推荐远程） | 支持坚果云 / Alist / Nextcloud / NAS，外网随时同步；支持电脑端中转或手机端无人值守 | 必须使用私有 HTTPS 目录，严禁公开分享链接 | 异地多机或全自动无人值守 |
| **Syncthing / GitHub Private Repo** | 纯 P2P 或免费带历史 | 需额外客户端或严格防止误设为 Public 仓库 | 已有对应基础设施的用户 |

### WebDAV 无感同步模块（Magisk / KernelSU / APatch 通用）

仓库内 [module/](./module) 是一个纯脚本轻量化模块（无 `system/` 挂载、无 Zygisk 注入），用于实现**一次配置、后续长期无感同步**：
- **后台机制**：`service.sh` 开机等待网络后运行，此后每 **6 小时**自动检查一次（空闲纯 `sleep` 零 CPU，主力机半个月不重启也会自动续签/拉取；开机代理未就绪会在 3 分钟后重试）；
- **状态可见 & 手动触发**：每次运行自动把时间与结果写回 `module.prop` 的 `description`，打开管理器一眼可见；点管理器原生 **「操作」(`action.sh`)** 按钮可随时手动同步；
- **零解包、免音量键配置**：支持以下三种部署方式任选其一，无需解包改 zip：

#### 方式 1：电脑一键免重启热装（推荐，最省事）
1. 复制 [scripts/keybox_sync.conf.example](./scripts/keybox_sync.conf.example) 为仓库根目录的 `keybox_sync.conf`（已 gitignore），填好私有 HTTPS WebDAV URL / 账号 / 密码。
2. 连接手机（仅此一次需要 ADB Shell Root），执行：
   ```powershell
   # 签发机（如小米 14）：写入 conf (600) + 热装模块 + 立即拉起守护并试跑，无需重启手机
   .\run.bat webdav --action deploy-issuer

   # 消费机（如小米 17 / 天玑 / Tensor）：写入 conf (600) + 热装模块 + 立即拉起守护并试跑，无需重启手机
   .\run.bat webdav --action deploy-consumer
   ```
   完成后即可拔线，后续全自动在手机后台以 `uid 0` 运行，不再需要电脑或 ADB Shell Root。

#### 方式 2：刷入通用模块 zip + 手机端 WebUI 配置（全程无需电脑连接手机）
1. 在电脑离线打包通用 zip（不含任何账号密码，无需连接手机）：
   ```powershell
   .\run.bat webdav --action build-zip
   ```
   输出至 `.local/keybox-webdav-sync.zip`。
2. 在手机 KernelSU / APatch / Magisk 管理器中刷入 zip（常规重启一次生效）；
3. 在管理器模块页点击 **WebUI / 打开**，用手机键盘直接填写角色、WebDAV URL、账号、密码并点 **「保存配置」** 与 **「立即同步」**（配置以 `chmod 600` 存入 `/data/adb/keybox_sync.conf`，升级模块不丢失）。
   - 若不想在多台手机重复输入，也可在电脑打包**个人私有 zip**（仅限自用，严禁外传）：
     ```powershell
     .\run.bat webdav --action build-zip --embed-config --role consumer
     ```

#### 方式 3：电脑端中转（手机不留任何脚本与密码）
```powershell
# 旧机签发并由电脑上传至 WebDAV
.\run.bat issue-rkp --upload
# 新机由电脑从 WebDAV 拉取并原子写入 + 热刷新 GMS
.\run.bat webdav --action pull
```

> **运行前提说明**：
> - 手机端模块日常运行由 KernelSU / APatch / Magisk 后台直接以 root 执行，**无需 ADB 也无需开终端**；
> - **签发机**调用 Google RKP 依赖 [root_tun_route.sh](./scripts/device/root_tun_route.sh) 与代理在线；**消费机**若使用国内直连 WebDAV（如坚果云 / 国内 NAS）则不依赖代理；
> - 当旧 Keybox 在到期前被提前热替换时，`TEESimulator-RS` / `OhMyKeymint` 自动热重载即可生效，无需重启手机或强杀 GMS（若希望替换时强制清 GMS 缓存，可在 WebUI 勾选「自动清理 GMS 缓存」）。

### 安全红线
- **绝不公开泄露私有 `keybox.xml`**（不发群、不传公开 GitHub、不开公开网盘直链）；
- 本机配置文件 `keybox_sync.conf`、私有打包 zip 与 `.local/` 均已加入 `.gitignore`，手机端 `/data/adb/keybox_sync.conf` 仅 root 可读（`chmod 600`）；
- 所有写入 `keybox.xml` 的流程均先校验 XML 与证书/私钥结构，再通过同目录临时文件原子 `mv` 覆盖，拉取失败绝不破坏当前有效 Keybox。

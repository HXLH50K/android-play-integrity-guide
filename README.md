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
| `.\run.bat webdav --action pull` | 电脑从 WebDAV 拉取并推到手机（支持 `pull` / `push` / `deploy-issuer` / `deploy-consumer`） |
| `.\run.bat reload-gms` | 清理 `persistent_keys` 与 GMS DroidGuard 缓存（`dg.db*` + `app_dg_cache/*`）并重启 GMS / Play 商店 |

> 多设备快捷指定示例：`.\run.bat -s <序列号> doctor`；双机直连示例：`.\run.bat sync-usb --from <旧机> --to <新机> --provision`。

### 目录结构

```text
.
├── run.bat / run.sh                 # 电脑端一键入口（双击进菜单 / 支持 CLI 子命令）
├── scripts/
│   ├── pi_tool.py                   # 电脑端主工具（Python 3 标准库，零外部依赖）
│   ├── keybox_sync.conf.example     # WebDAV 配置模板（复制到根目录 keybox_sync.conf 使用）
│   └── device/                      # 由电脑端自动推送的手机端脚本（无需手动复制）
│       ├── root_tun_route.sh
│       ├── rkp_issuer_webdav.sh
│       ├── keybox_pull_webdav.sh
│       └── keybox_sync_service.sh
└── tests/test_pi_tool.py            # 核心检查与校验逻辑单元测试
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

高通早期平台（如骁龙 8 Gen 3 / SM8650，小米 14）的 KeyMint TA 允许通过 `Duck ToolBox` 的 `Device RKP Issuer` 用软件密钥走 `CSR_V2` 向 Google RKP 服务器签发**本机私有 14 天 RKP Keybox**；而**骁龙 8 Elite Gen 5（SM8850，小米 17 系列）等新平台已在固件中封堵该接口**（`CSR_V2` 返回 `invalid payload length`，且 KeyMint v3+ 已移除 RKP v1）。

### 场景 A：手头有可自签 RKP 的旧设备（如小米 14 / SM8650）—— 最优解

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

### 场景 B：只有小米 17（SM8850 等无法自签的新机）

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

### WebDAV 配置与一键部署

1. 复制 [scripts/keybox_sync.conf.example](./scripts/keybox_sync.conf.example) 为仓库根目录的 `keybox_sync.conf`（已被 `.gitignore` 忽略），填入私有 HTTPS WebDAV 地址与凭据。
2. **模式一：电脑端中转（手机不留任何账号密码）**
   ```powershell
   # 旧机签发并上传至 WebDAV
   .\run.bat issue-rkp --upload
   # 或直接上传当前设备已有 keybox.xml
   .\run.bat webdav --action push

   # 新机从 WebDAV 拉取、校验并原子安装 + 热刷新 GMS
   .\run.bat webdav --action pull
   ```
3. **模式二：手机端开机全自动（由电脑一键部署）**
   ```powershell
   # 连接签发机（如小米 14）：推送 conf (600) + rkp_issuer_webdav.sh + service.d 开机触发器
   .\run.bat webdav --action deploy-issuer

   # 连接消费机（如小米 17）：推送 conf (600) + keybox_pull_webdav.sh + service.d 开机触发器
   .\run.bat webdav --action deploy-consumer
   ```
   部署后手机开机联网将自动检查：签发机满 11 天自动重签并上传，消费机仅在校验通过且 SHA-256 变化时原子替换（日志见 `/data/local/tmp/keybox_sync.log`）。

### 安全红线
- **绝不公开泄露私有 `keybox.xml`**（不发群、不传公开 GitHub、不开公开网盘直链）；
- 本机配置文件 `keybox_sync.conf` 与 `.local/` 均已加入 `.gitignore`，手机端 `/data/adb/keybox_sync.conf` 仅 root 可读（`chmod 600`）；
- 所有写入 `keybox.xml` 的流程均先校验 XML 与证书/私钥结构，再通过同目录临时文件原子 `mv` 覆盖，拉取失败绝不破坏当前有效 Keybox。

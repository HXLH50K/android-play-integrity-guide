# Android Play Integrity 实战与多设备 Keybox 维护指南

> 适用环境：Android 13–17（已测 Android 17 / KernelSU / Zygisk Next），侧重纯开源、低冲突、长期可维护方案。

## 1. 推荐模块栈与从 0 开始搭建

### 核心组合（职责单一、不互相覆盖）

| 角色 | 推荐模块 | 说明 |
| --- | --- | --- |
| Root | KernelSU / ReSukiSU / APatch | 二选一，勿混装 |
| Zygisk | [Zygisk Next](https://github.com/Dr-TSNG/ZygiskNext) 或 ReZygisk | 供 PIF / HMA 注入 |
| TEE 模拟后端（二选一） | [TEESimulator-RS](https://github.com/Enginex0/TEESimulator-RS) 或 [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) | 只装一个；**不要**再装原版 TrickyStore 或混装 |
| 指纹与 Prop 伪装 | [Play Integrity Fix [INJECT]](https://github.com/KOWX712/PlayIntegrityFix/tree/inject_s) | `inject-s` 分支（`pif.prop`），负责 GMS/Play 商店伪装与安全补丁同步 |
| RKP 签发与辅助 | [Duck ToolBox Lite](https://github.com/eltavine/Duck-ToolBox) | MIT 开源、无多余 Zygisk 注入；提供本机 Device RKP 签发与 `prop.sh` |

> **避坑：不建议同时使用 `TA_enhanced`（Tricky Addon Enhanced）**
> 1. 其 `prop.sh` 使用 `resetprop-rs -w sys.boot_completed 0` 会开机永久卡死（语义与 Magisk `resetprop` 相反）；
> 2. 开启 `security_patch.auto_update` 会与 PIF 的 `pif_auto_security_patch` 互相覆盖 `security_patch.txt`；
> 3. 内置公开 Keybox 源常过期或为空，但界面仍会显示旧源名称误导排查。

### 从 0 配置步骤

1. **刷入基础模块并重启**：按顺序安装 `Zygisk Next` → `TEESimulator-RS`（或 `OhMyKeymint`）→ `Play Integrity Fix [INJECT]` → `Duck ToolBox Lite`，重启生效。
2. **先解决 Root 联网问题**：部署 [scripts/root_tun_route.sh](./scripts/root_tun_route.sh)（见第 2 节），保证后续在手机端可直接拉取 PIF 指纹与签发 RKP。
3. **配置 `target.txt`**（`TEESimulator-RS` 位于 `/data/adb/tricky_store/target.txt`）：
   - 至少包含以下核心目标（`!` 表示强制使用 Keybox 生成证书链）：
     ```text
     com.google.android.gms!
     com.google.android.gsf!
     com.android.vending!
     gr.nikolasspyr.integritycheck
     ```
   - 其它需要过校验的应用按需加入即可。
4. **配置 PIF 并同步安全补丁**：
   - 在 PIF WebUI 中开启：`spoofBuild=true`、`spoofProps=true`、`spoofVendingBuild=true`；**关闭** `spoofProvider=false`（使用 TEE 后端时必关）、`spoofVendingSdk=false`；官方 `releasekey` ROM 关闭 `spoofSignature=false`。
   - 开启「同步安全补丁」（等效执行 `sh /data/adb/modules/playintegrityfix/security_patch.sh --enable`），然后点击「获取」更新最新 Canary `pif.prop`。这会自动统一 `pif.prop`、`system.prop`、`ro.build.version.security_patch` 与 `/data/adb/tricky_store/security_patch.txt`。
5. **写入有效 `keybox.xml`**（见第 3 节），路径 `/data/adb/tricky_store/keybox.xml`（`OhMyKeymint` 为 `/data/misc/keystore/omk/keybox.xml`）。
6. **清缓存验证**：重启设备（或见第 4 节热刷新步骤），用 Play Integrity API Checker 验证 `BASIC / DEVICE / STRONG`。

---

## 2. 解决 Root 模块联网问题（不破坏分应用代理）

### 为什么会失败
使用 v2rayNG 分应用**白名单模式**（仅代理勾选 App，QQ/微信等国内应用不进 `tun0`）时，系统 `uid 0`（root）不在 `tun0` 的 `ip rule` 白名单中，导致所有 Root 脚本/二进制（`autopif.sh`、`duckd`、`curl`）直连 GitHub / Google 超时或被重置。

### 为什么不建议开 v2rayNG Root 模式
- **白名单模式 + Root 模式**：`uid 0` 仍不会被代理，且 v2rayNG 会强制劫持全机 53 端口 DNS 进内核，容易影响未勾选国内 App 的 DNS 解析。
- **绕过/全局模式 + Root 模式**：容易把未手动排除的国内 App 送进代理，且 App 异常被杀时残留 `iptables` 规则会导致整机断网。

### 推荐方案：`service.d` 单条策略路由守护（零副作用）

原理：Android `netd` 会在普通 `connect()` 时打默认网口 mark，但不会打 `0x10000`（`explicitlySelected`）和 `0x20000`（`protectedFromVpn`）。在 `tun0` 存在时加一条优先级 `13001` 的规则：

```sh
/system/bin/ip rule add priority 13001 from all fwmark 0x0/0x30000 iif lo uidrange 0-0 lookup <tun0_table>
```

效果：
- 仅作用于 `uid 0` 未显式指定网口的流量 → 所有 Root 脚本与二进制（`curl` / `duckd` / `autopif.sh`）**无需传任何代理参数**即可无缝走 `tun0`；
- 非 root 应用（QQ/微信等）完全不匹配 `uidrange 0-0`，**100% 直连**；
- `netd` 代表国内应用发出的显式 DNS 查询带 `0x10000/0x20000` 标记，局域网段也不在 `table tun0` 内，**均不受影响**；
- 监听 `ip monitor link`（空闲零 CPU），关闭 v2rayNG 后自动删除规则并回退直连，不会断网。

**部署方式**：将 [scripts/root_tun_route.sh](./scripts/root_tun_route.sh) 推送至 `/data/adb/service.d/root_tun_route.sh`，赋权 `755` 即可开机自启。

> **KernelSU 踩坑提示**：KSU 执行 `service.d` 默认使用 `ASH_STANDALONE=1 busybox sh`，其内置 `ip` 不支持 `monitor`/`uidrange`，脚本内**必须写死 `/system/bin/ip` 与 `/system/bin/getprop`**，后台 PID 需用外部 `$!` 记录而非子 shell 内的 `$$`。

**验证命令**：
```sh
/system/bin/ip rule show priority 13001
/system/bin/ip route get 1.1.1.1 uid 0          # 应走 dev tun0
/system/bin/ip route get 1.1.1.1 uid <微信UID>  # 应走 dev wlan0 / rmnet
curl -sI https://android.googleapis.com/attestation/status | head -n 1
```

---

## 3. 分场景方案：只有新机（如小米 17）vs 有可用旧机（如小米 14）

高通早期平台（如骁龙 8 Gen 3 / SM8650，小米 14）的 KeyMint TA 允许通过 `Duck ToolBox` 的 `Device RKP Issuer` 用软件密钥走 `CSR_V2` 向 Google RKP 服务器签发**本机私有 14 天 RKP Keybox**；而**骁龙 8 Elite Gen 5（SM8850，小米 17 系列）等新平台已在固件中封堵该接口**（`CSR_V2` 返回 `invalid payload length`，且 KeyMint v3+ 已移除 RKP v1）。

### 场景 A：手头有可自签 RKP 的旧设备（如小米 14 / SM8650）—— 最优解

将旧设备作为**个人私有 RKP 签发机**：
1. 在旧机上用 Duck ToolBox Lite 检查 `rkp-device status`（`blockers` 为空即具备条件）；
2. 签发私有 Keybox（有效期约 14 天，30 天签发计数仅为你个人设备次数，不与全网共享，几乎无吊销风险）：
   ```sh
   sh /data/adb/modules/duck-toolbox-lite/bin/duckctl.sh rkp-device provision \
     --protocol auto --acknowledge-limitations \
     --output /data/adb/tricky_store/keybox.xml
   ```
3. 将这份私有 `keybox.xml` 分发给你名下的所有设备（含小米 17 等新机），见第 5 节自动分发方案。

> 经验提醒：Google RKP 后端对单台设备 30 天内签发次数有限额，正常每 11–13 天签发一次即可，不要频繁重复测试签发。

### 场景 B：只有小米 17（SM8850 等无法自签的新机）

无法走本机 RKP 签发时，有三条务实路径：

1. **公开未吊销 RKP 池（最省事，适合日常追求三绿）**
   - 推荐将底层后端换为 [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) + [omk-keybox-updater](https://github.com/D3SOX/microg-play-store-workarounds/tree/master/modules/omk-keybox-updater)：一键拉取公开源（如 `MeowDump/Integrity-Box` 的 `Megatron` / `Yurikey`），严格校验 Google 根证书、有效期及官方 CRL，仅在有效且更新时替换，到期前 2 天系统通知提醒。
   - 若继续使用 `TEESimulator-RS`，也可手动或用脚本拉取未吊销的公开 RKP Keybox 并热替换 `/data/adb/tricky_store/keybox.xml`。
   - 缺点：公开 RKP 有效期短（~12 天）且存在随时被 Google 吊销/软封禁的可能。
2. **找朋友/备用旧机提供个人小范围私有 RKP**
   - 任意一台支持 `Duck ToolBox` Device RKP 的闲置旧机即可作为长期私有签发源（几台自用机共享一份私有 Keybox 远比全网公开池稳）。
3. **只保 `MEETS_BASIC_INTEGRITY`（零维护）**
   - 如果不依赖 Google Wallet 或强制要求 Device/Strong 的海外银行 App，只需将 `com.google.android.gms` / `com.android.vending` / `com.google.android.gsf` 从 `target.txt` 移除（或禁用 TEE 后端），即可稳定通过 `BASIC`，不会因 Keybox 过期掉成三红。

---

## 4. 后续维护与常见排障

### 周期维护清单

| 项目 | 周期 | 操作 |
| --- | --- | --- |
| 本机私有 RKP Keybox | 每 11–13 天（证书约 14 天过期） | 旧机重新执行 `rkp-device provision` 并同步到其它设备（或自动化处理） |
| PIF Canary 指纹 | 每 ~1 个月（或官方封禁上一版 Canary 时） | 打开 PIF WebUI 点击「获取」，或执行 `sh /data/adb/modules/playintegrityfix/autopif.sh` |
| 安全补丁日期 | 随 PIF 自动同步 | 确保 `/data/adb/tricky_store/pif_auto_security_patch` 存在即可 |

### 免重启热替换 Keybox 完整流程

`TEESimulator-RS` 监听目录变动可自动热重载 `keybox.xml`，但若从已吊销/过期 Keybox 切换过来，建议顺手清理内存与缓存以避免旧 verdict 残留：

```sh
# 1. 原子替换 keybox.xml（避免半写入）
cp /path/to/new_keybox.xml /data/adb/tricky_store/.keybox.tmp
chmod 644 /data/adb/tricky_store/.keybox.tmp
mv -f /data/adb/tricky_store/.keybox.tmp /data/adb/tricky_store/keybox.xml

# 2. 清空旧持久化密钥并重启 TEESimulator（可选，切换失效 keybox 时推荐）
rm -rf /data/adb/tricky_store/persistent_keys/*
killall TEESimulator 2>/dev/null || true

# 3. 联动清理 GMS DroidGuard 缓存并重启 GMS / Play 商店
am force-stop com.android.vending
for p in $(pidof com.google.android.gms.unstable com.google.android.gms); do kill -9 "$p" 2>/dev/null || true; done
rm -rf /data/user/0/com.google.android.gms/app_dg_cache/* /data/user/0/com.google.android.gms/databases/dg.db*
```

### 常见坑位速查

- **`Play Integrity API Checker` 报 `INTERNAL_ERROR (-100)`**：常见于只删了 `app_dg_cache/*` 但未同时删除 `databases/dg.db*`，导致 DroidGuard 报 `VM key ... not found in the cache`。按上面第 3 步同时清理 `dg.db*` 与 `app_dg_cache/*` 并重启 GMS 即可恢复。
- **`Duck ToolBox Lite` 显示 `0 targets`**：因 `TEESimulator-RS` 使用模块 ID `tricky_store` 且 `versionCode >= 246`，Duck ToolBox 会按上游新版 TrickyStore 的 `config.ini` 读取；实际 `TEESimulator-RS` 仍正常读取 `target.txt`，不影响使用。若想直接在 Duck WebUI 管理应用列表，可改用原生适配的 `OhMyKeymint`。
- **突然掉三红**：优先检查两点——`keybox.xml` 是否过期或进了 [Google CRL](https://android.googleapis.com/attestation/status)；`pif.prop` 指纹是否过期。

---

## 5. 多设备 Keybox 同步与全自动分发

个人拥有 2–5 台设备（例如 1 台可签发旧机 + 多台新机）时，完全可以实现**无人值守全自动闭环**：

```text
[签发机: 如 Mi 14 / SM8650]
  定时/开机检测距离上次签发 >= 11 天
    → duckctl.sh rkp-device provision 签发新 14 天私有 RKP
    → 校验 XML 有效 → 更新本机 keybox.xml → 上传至私有同步通道
                                                    │
         ┌──────────────────────────────────────────┴──────────────────────────────────────────┐
         ▼                                                                                     ▼
[消费机 A: 如 Mi 17 / SM8850]                                                        [消费机 B / 平板]
  定时/开机拉取 → 校验 XML 有效且 SHA256 有变化 → 原子 mv 替换 keybox.xml（自动热重载，无需重启）
```

### 同步通道对比

| 方案 | 优点 | 缺点 / 注意 | 适用人群 |
| --- | --- | --- | --- |
| **WebDAV 自动分发**（推荐） | 纯 `curl` 实现、零额外 App、支持坚果云 / Alist / Nextcloud / 自建 NAS / Cloudflare Worker，跨外网随时同步 | 第三方云盘建议用私有目录或简单加密，勿用公开分享链接 | 最通用，推荐首选 |
| **Syncthing P2P 同步** | 纯点对点、不经第三方云端、局域网秒同步，无需服务器 | 需设备均安装 Syncthing 且用一个小脚本桥接 `/sdcard/Sync/` ↔ `/data/adb/tricky_store/keybox.xml` | 已经在用 Syncthing 的设备 |
| **GitHub Private Repo** | 免费、自带提交历史、`curl` + Fine-grained PAT 即可读写 | **严禁**设为 Public 仓库（否则几小时内被爬虫扒走吊销）；依赖代理 | 习惯 GitHub API 的开发者 |

### WebDAV 自动化落地示例

仓库内提供了可直接改造部署的极简脚本模板（零外部依赖，仅需系统自带 `curl` / `sha256sum`）：
1. 复制 [scripts/keybox_sync.conf.example](./scripts/keybox_sync.conf.example) 为各设备的 `/data/adb/keybox_sync.conf`（权限设为 `chmod 600`），填入私有 WebDAV 地址与账号/密码（**不要提交到任何公开仓库**）。
2. **签发机（如小米 14）**：部署 [scripts/rkp_issuer_webdav.sh](./scripts/rkp_issuer_webdav.sh) 到 `/data/adb/rkp_issuer_webdav.sh`。
   - 脚本记录上次签发时间戳，距离上次签发未满 11 天自动跳过；满 11 天且网络连通（依赖 `root_tun_route.sh`）时自动签发、校验 XML、更新本机并 `PUT` 到 WebDAV。
3. **消费机（如小米 17）**：部署 [scripts/keybox_pull_webdav.sh](./scripts/keybox_pull_webdav.sh) 到 `/data/adb/keybox_pull_webdav.sh`。
   - 拉取 WebDAV 文件 → 校验包含 `<AndroidAttestation>` 与私钥/证书闭合标签 → 与本机 SHA-256 不同才原子 `mv` 替换，拉取失败绝不破坏当前有效 Keybox。
4. **触发时机（任选其一）**：
   - **最稳妥（开机后自动检查一次）**：在 `/data/adb/service.d/` 建一个轻量包装脚本，等待联网后后台调用对应脚本（或使用 BusyBox `crond` 每天检查一次，例如 `0 4 * * * /data/adb/keybox_pull_webdav.sh`）。
   - **Syncthing 变体**：只需把签发脚本最后的 `curl -T` 改成 `cp -f "$OUT" /sdcard/Sync/private-keybox/keybox.xml`，消费端脚本把 `curl -fsSL` 改成从 `/sdcard/Sync/private-keybox/keybox.xml` 读取并比对 SHA-256 原子替换即可。

### 安全红线
- **绝不公开泄露私有 `keybox.xml`**（不发群、不传公开 GitHub、不开公开网盘直链）；
- 配置文件 `/data/adb/keybox_sync.conf` 仅 root 可读（`chmod 600`）；
- 所有写入 `/data/adb/tricky_store/keybox.xml` 的脚本必须先校验下载/生成结果非空且结构完整，再通过同目录临时文件原子 `mv` 覆盖。

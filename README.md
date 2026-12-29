# Android Play Integrity & Multi-Device Keybox Guide

**English** | [简体中文](./README.zh-CN.md)

> Target environment: Android 13–17 (tested on Android 17 / KernelSU / Zygisk Next). Focused on pure open-source, low-conflict, long-term maintainable setups. All maintenance tasks are wrapped in a **zero-dependency PC ADB tool**—no manual shell typing on the phone.

---

## 1. One-Click PC Tool (Quick Start)

### Prerequisites
- **PC**: Python 3.8+ (standard library only, zero external dependencies) and `adb` (Android Platform-Tools, auto-detected via `PATH` or standard SDK paths).
- **Phone**: USB Debugging enabled, and Root granted to **Shell (`com.android.shell`, uid 2000)** in KernelSU / APatch / Magisk Manager.

### Built-in Preflight Checks
Every command automatically checks and reports actionable hints for:
- `adb` availability (falls back to common Android SDK directories when not in `PATH`);
- Device connection state (missing, `unauthorized`, `offline`, etc.);
- **Multiple ADB devices**: interactive numbered picker in interactive mode, or `-s <serial>` prompt in CLI/non-interactive mode;
- **ADB Shell Root**: auto-detects `adb root`, `su -c`, and `su 0`;
- Automatic Unix `LF` normalization for pushed scripts, plus mandatory XML/PEM validation and same-directory atomic replacement for `keybox.xml` (auto-detecting `TEESimulator-RS` vs `OhMyKeymint` paths while preserving SELinux contexts).

### Usage

- **Interactive menu**: double-click [run.bat](./run.bat) on Windows (or run `.\run.bat`), or `./run.sh` on macOS / Linux.
- **CLI subcommands** (Windows: `.\run.bat`, macOS / Linux: `./run.sh`):

| Command | Description |
| --- | --- |
| `.\run.bat doctor` | Inspect ADB / Root / module conflicts / `target.txt` / Root TUN route / Keybox cert expiry |
| `.\run.bat setup` | Base setup: deploy `root-tun-route` + merge core `target.txt` entries + refresh PIF (optional `--keybox <path>`) |
| `.\run.bat tun-route` | Zero-reboot hot-install & verify `root-tun-route` (`--remove` to uninstall) |
| `.\run.bat update-pif` | Enable PIF security patch sync and fetch latest Canary `pif.prop` |
| `.\run.bat issue-rkp --out .local\keybox.xml` | Provision a private RKP Keybox on an eligible issuer device and install (with optional local backup) |
| `.\run.bat install-keybox <path>` | Validate and atomically install a local `keybox.xml` with GMS cache hot-reload |
| `.\run.bat sync-usb` | **Direct 2-device USB sync**: copy Keybox between two connected phones (add `--provision` to issue first) |
| `.\run.bat build-modules` | Build all three flashable module zips offline (`root-tun-route`, `keybox-webdav-push`, `keybox-webdav-pull`) |
| `.\run.bat install-module tun\|push\|pull` | Zero-reboot hot-install the selected module onto the connected device |
| `.\run.bat reload-gms` | Clear `persistent_keys` & GMS DroidGuard cache (`dg.db*` + `app_dg_cache/*`) and restart GMS / Play Store |

> Multi-device example: `.\run.bat -s <serial> doctor`; two-device USB sync: `.\run.bat sync-usb --from <issuer> --to <receiver> --provision`. Prebuilt module zips are available in **GitHub Releases**, or build locally via `.\run.bat build-modules`.

### Repository Layout

```text
.
├── run.bat / run.sh                 # PC entrypoints (interactive menu / CLI subcommands)
├── modules/                         # Three universal KSU / APatch / Magisk modules (prebuilt zips in Releases)
│   ├── root-tun-route/              # Zero-config uid 0 -> tun0 policy routing module (Action toggle)
│   ├── keybox-webdav-push/          # Issuer module: uploads keybox-<id>.xml only on local change (0 idle traffic) + WebUI
│   └── keybox-webdav-pull/          # Receiver module: 24h PROPFIND pulls newest keybox by mtime + WebUI
├── scripts/
│   └── pi_tool.py                   # PC manager (Python 3 stdlib only)
└── tests/test_pi_tool.py            # Unit & mock-WebDAV shell integration tests
```

---

## 2. Recommended Module Stack & Setup from Scratch

### Core Stack (Single-Responsibility, Non-Overlapping)

| Role | Module | Notes |
| --- | --- | --- |
| Root | KernelSU / ReSukiSU / APatch | Pick one; never mix |
| Zygisk | [Zygisk Next](https://github.com/Dr-TSNG/ZygiskNext) or ReZygisk | Injection for PIF / HMA |
| TEE Backend (pick one) | [TEESimulator-RS](https://github.com/Enginex0/TEESimulator-RS) or [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) | Install only one; **do not** mix with legacy TrickyStore |
| Fingerprint / Prop Spoof | [Play Integrity Fix [INJECT]](https://github.com/KOWX712/PlayIntegrityFix/tree/inject_s) | `inject-s` branch (`pif.prop`) for GMS/Play spoofing & security patch sync |
| RKP Provisioning | [Duck ToolBox Lite](https://github.com/eltavine/Duck-ToolBox) | MIT open-source, no extra Zygisk injection; Device RKP provisioning (issuer device only) |

> **Pitfall: Avoid `TA_enhanced` (Tricky Addon Enhanced)**
> 1. Its `prop.sh` calls `resetprop-rs -w sys.boot_completed 0`, which hangs boot indefinitely (inverted semantics vs Magisk `resetprop`);
> 2. `security_patch.auto_update` conflicts with PIF's `pif_auto_security_patch` over `security_patch.txt`;
> 3. Built-in public keybox feeds frequently expire/empty while the UI still displays stale source names.

### Step-by-Step Setup

1. **Flash base modules & reboot**: `Zygisk Next` → `TEESimulator-RS` (or `OhMyKeymint`) → `Play Integrity Fix [INJECT]` → (issuer phone only) `Duck ToolBox Lite`. Reboot and grant Root to **Shell**.
2. **Verify PIF WebUI toggles**: enable `spoofBuild=true`, `spoofProps=true`, `spoofVendingBuild=true`; **disable** `spoofProvider=false` (mandatory with a TEE backend) and `spoofVendingSdk=false`; disable `spoofSignature=false` on official `releasekey` ROMs.
3. **Run base setup from PC** (connect USB with proxy active if needed):
   ```powershell
   .\run.bat setup
   ```
   Deploys `root-tun-route`, non-destructively merges core `/data/adb/tricky_store/target.txt` entries (`com.google.android.gms!`, `com.google.android.gsf!`, `com.android.vending!`, `gr.nikolasspyr.integritycheck`), enables PIF patch sync, and pulls the latest Canary `pif.prop`.
4. **Install a valid `keybox.xml`** (see Section 4):
   ```powershell
   .\run.bat install-keybox <path-to-keybox.xml>
   ```
5. **Verify**: run `.\run.bat doctor` to confirm zero warnings, then verify `BASIC / DEVICE / STRONG` in Play Integrity API Checker.

---

## 3. Root Module Networking (Without Breaking Per-App VPN Proxy)

Under per-app allowlist VPN proxies, `uid 0` (root) bypasses `tun0` policy routing, causing root scripts (`autopif.sh`, `duckd`, etc.) to fail connecting directly.

[modules/root-tun-route](./modules/root-tun-route) is a zero-config KSU / APatch / Magisk module that watches `tun0` and adds a `uid 0`-only policy rule whenever any VPN proxy is active (works with **any `tun0`-based VPN client**) without affecting non-root app routing:

```sh
/system/bin/ip rule add priority 13001 from all fwmark 0x0/0x30000 iif lo uidrange 0-0 lookup <tun0_table>
```

**Install & Control**:
- **Phone**: flash `root-tun-route.zip` from GitHub Releases (or build with `.\run.bat build-modules`);
- **PC zero-reboot hot-install / remove**:
  ```powershell
  .\run.bat tun-route          # Hot-install & verify (cleans legacy service.d copy)
  .\run.bat tun-route --remove # Stop daemon, delete rule 13001 & uninstall
  ```
- **Quick toggle**: tap the module's **Action** button in your Root manager to pause/resume rule 13001 and inspect current `uid 0` routing.

> **Behavior notes**:
> - **VPN off**: rule is automatically withdrawn when `tun0` is down; `uid 0` falls back to default direct routing.
> - **Direct bypass / custom proxy ports**: modules like `keybox-webdav-push/pull` default to direct connections (bypassing `tun0` via `uid 2000`) and also support custom HTTP/SOCKS5 proxy URLs in their WebUI.

---

## 4. Scenarios: New Phone Only (e.g. Xiaomi 17) vs Eligible Older Phone (e.g. Xiaomi 14)

Keep two concepts distinct:
- **Consuming `keybox.xml` is SoC-agnostic**: RKP cert chains bind only to the public-key hash (no serial/IMEI/model), and `TEESimulator-RS` / `OhMyKeymint` intercept Keystore2 in userspace—**any rooted Qualcomm, MediaTek Dimensity, Tensor, or Exynos phone** can import and use the same `keybox.xml`.
- **Self-provisioning a private RKP Keybox** is strictly gated by SoC generation and KeyMint TA firmware patches.

### SoC Compatibility Overview

| Platform / Representative SoC | Can **Use** Keybox | Can **Self-Issue** RKP | Notes |
| --- | --- | --- | --- |
| **Qualcomm Snapdragon 8 Gen 1 / 8+ Gen 1 / 8 Gen 2**<br>(SM8450 / SM8475 / SM8550) | Yes | **Mostly Yes** (firmware-dependent) | Supports `CSR_V2` or PureSoft `HBK=0` legacy `V1 AIDL` / `v1-native` (older SM8250 generally lacks RKP/CSR_V2) |
| **Qualcomm Snapdragon 8 Gen 3 / 7+ Gen 3**<br>(SM8650 / SM7675, e.g. Xiaomi 14) | Yes | **Boundary gen: depends on TA patch** | Unpatched TA firmware (e.g. tested Xiaomi 14) reliably issues via `CSR_V2`; patched newer ROMs (e.g. some OnePlus SM8650/SM7675 builds) return TA `-18` |
| **Qualcomm Snapdragon 8 Elite / 8 Elite Gen 5**<br>(SM8750 / SM8850, e.g. Xiaomi 17 series) | Yes | **No** | Firmware blocks software-key `CSR_V2` (`-18` / `invalid payload length`) and KeyMint v3+ removed legacy V1 paths |
| **MediaTek Dimensity**<br>(8300 / 9200 / 9300 / 9400 / 9500, etc.) | Yes | **No (experimental only)** | No Qualcomm `/dev/smcinvoke`; treat as **consumer device** |
| **Google Tensor / Samsung Exynos / Other non-Qualcomm** | Yes | **No** | No Qualcomm KeyMint TA interface; import an existing `keybox.xml` as a **consumer device** |

> **Test to confirm**: TA patch levels vary by OEM/ROM within the same SoC generation; install Duck ToolBox Lite and run `.\run.bat issue-rkp` to verify on your device.

### Scenario A: You Have an Eligible Older Phone (Best Solution)

Use the older phone as a **private RKP issuer** (~14-day validity, never shared publicly, near-zero revocation risk):
- **Both phones connected over USB**:
  ```powershell
  .\run.bat sync-usb --provision
  ```
- **One phone at a time**:
  1. Connect issuer: `.\run.bat issue-rkp --out .local\keybox.xml` (`.local/` is gitignored);
  2. Connect receiver: `.\run.bat install-keybox .local\keybox.xml`.

> Tip: Google RKP enforces a 30-day per-device quota—provision once every 11–13 days and avoid repeated test provisioning.

### Scenario B: Consumer-Only Devices (Snapdragon 8 Elite, Dimensity, Tensor, etc.)

1. **Public unrevoked RKP pool**: switch TEE backend to [OhMyKeymint](https://github.com/qwq233/OhMyKeymint) + [omk-keybox-updater](https://github.com/D3SOX/microg-play-store-workarounds/tree/master/modules/omk-keybox-updater) (auto-fetches, validates Google root/expiry/CRL, notifies before expiry), or install an unrevoked `keybox.xml` via `.\run.bat install-keybox <file>`. Trade-off: shorter lifetime (~12 days) and revocation risk.
2. **Private small-group issuer**: any spare older phone capable of `Duck ToolBox` Device RKP can feed multiple receivers via WebDAV.
3. **`MEETS_BASIC_INTEGRITY` only (zero maintenance)**: remove `com.google.android.gms` / `com.android.vending` / `com.google.android.gsf` from `target.txt` (or disable the TEE backend) if you don't need Google Wallet or Strong-enforcing apps.

---

## 5. Routine Maintenance & Troubleshooting

### Maintenance Schedule

| Task | Cadence | One-Click Command |
| --- | --- | --- |
| Health check & cert days remaining | Anytime | `.\run.bat doctor` |
| Private RKP Keybox rotation | Every 11–13 days (~14d expiry) | `.\run.bat sync-usb --provision` or WebDAV auto-sync |
| PIF Canary fingerprint & security patch | ~Monthly (or when expired) | `.\run.bat update-pif` |
| Clear stale DroidGuard cache after swapping keybox | On revoked/expired keybox | `.\run.bat reload-gms` (auto-run by `install-keybox`) |

### Common Issues

- **`Play Integrity API Checker` returns `INTERNAL_ERROR (-100)`**: usually caused by deleting `app_dg_cache/*` without deleting `databases/dg.db*` (`VM key ... not found in the cache`). Run `.\run.bat reload-gms`.
- **`Duck ToolBox Lite` shows `0 targets`**: `TEESimulator-RS` uses module ID `tricky_store` with `versionCode >= 246`, causing Duck ToolBox to look for upstream `config.ini`; `TEESimulator-RS` still reads `target.txt` normally.
- **Sudden drop to no green verdicts**: run `.\run.bat doctor` and check (1) whether `keybox.xml` expired or entered the [Google CRL](https://android.googleapis.com/attestation/status), and (2) whether `pif.prop` expired.

---

## 6. Multi-Device Auto-Sync (Dual-Module WebDAV)

With one or more issuer devices and any number of receiver devices, install two dedicated KSU / APatch / Magisk modules to sync `keybox.xml` automatically over WebDAV (or use `.\run.bat sync-usb` over USB):

| Module | Install On | Role & Bandwidth Policy |
| --- | --- | --- |
| [keybox-webdav-push](./modules/keybox-webdav-push) | **Issuer** (e.g. Xiaomi 14) | Pure local SHA-256 check every 6h (**0 bytes network traffic** when unchanged); uploads valid XML as `keybox-<device_id>.xml` only when changed (multiple issuers safely share one WebDAV folder without overwriting each other; WebUI displays the local device ID for verification) |
| [keybox-webdav-pull](./modules/keybox-webdav-pull) | **Receiver** (e.g. Xiaomi 17 / Dimensity / Tensor) | Polls every **24h** via WebDAV `PROPFIND` (`Depth: 1`), scans `keybox-*.xml` (plus legacy `keybox.xml`), and **pulls the newest file by server `getlastmodified`**; skips body download when unchanged and atomically replaces local `keybox.xml` after validation (WebUI shows current source filename & issuer ID) |

> Quota-friendly for free WebDAV hosts (e.g. Jianguoyun, Nextcloud, Alist/OpenList): idle issuers send zero requests and receivers run one `PROPFIND` per day (<0.1 MB/month). **Push and Pull are mutually exclusive on the same device** (blocked at zip install, PC hot-install, and runtime).

### Install & Configure (Set Once, Zero Maintenance)

1. **Install modules (pick either method)**:
   - **PC zero-reboot hot-install** (recommended):
     ```powershell
     .\run.bat install-module push   # on issuer device
     .\run.bat install-module pull   # on receiver device
     ```
   - **Or flash zips** from GitHub Releases (or built via `.\run.bat build-modules`) in KernelSU / APatch / Magisk Manager.
2. **Configure in module WebUI**:
   - Open the module's **WebUI** in your Root manager, fill in the **WebDAV base URL** (e.g. `https://dav.jianguoyun.com/dav/`), **remote folder** (e.g. `keybox`), username, and app password, pick network mode (defaults to **direct** bypassing `tun0`; switch to system root route or custom HTTP/SOCKS5 proxy if needed), then tap **Save** and trigger one manual push/pull.
   - Cross-check the device ID shown in the top card of the Push WebUI against the synced source filename & issuer ID shown in the Pull WebUI.
3. **Daily operation**:
   - Runs automatically in the background without PC/ADB or reboots;
   - Module `description` reflects the latest sync status (e.g. `[OK 12-19 12:30] unchanged (keybox-houji-3f8a1c.xml)`), and tapping the manager's native **Action (`action.sh`)** button triggers an immediate check;
   - Both `TEESimulator-RS` and `OhMyKeymint` hot-reload updated `keybox.xml` automatically.

### Security Rules
- **Never leak a private `keybox.xml`** (no public repos, chats, or public links);
- WebDAV credentials are stored locally at `/data/adb/keybox_webdav_*.conf` with `chmod 600` (root-only);
- Every write validates XML & PEM integrity and installs via same-directory atomic `mv`, so network errors never corrupt a working keybox.

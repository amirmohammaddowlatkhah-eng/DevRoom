<div align="center">

<img src="docs/banner.svg" alt="DevRoom — AI-Native Python IDE. MADE IN IRAN! Created by SoloDev" width="100%">

# DevRoom — AI-Native Python IDE

**A fully local, offline AI coding workspace for Python — with LAN team collaboration and silent auto-updates.**

[![Release](https://img.shields.io/github/v/release/amirmohammaddowlatkhah-eng/DevRoom?style=for-the-badge&label=latest%20release&color=89b4fa&cacheSeconds=300)](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/amirmohammaddowlatkhah-eng/DevRoom/total?style=for-the-badge&color=cba6f7)](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-a6e3a1?style=for-the-badge)](LICENSE)
[![Stars](https://img.shields.io/github/stars/amirmohammaddowlatkhah-eng/DevRoom?style=for-the-badge&color=f9e2af)](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/stargazers)

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-74c7ec?style=for-the-badge&logo=windows11&logoColor=white)
![Python](https://img.shields.io/badge/python-3.13-3776ab?style=for-the-badge&logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt%206)-41cd52?style=for-the-badge&logo=qt&logoColor=white)
![Made in Iran](https://img.shields.io/badge/MADE%20IN%20IRAN!-🇮🇷-239f40?style=for-the-badge)
![Created by SoloDev](https://img.shields.io/badge/Created%20by-SoloDev-f38ba8?style=for-the-badge)

[**⬇ Download latest release**](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/latest) · [Report a bug](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/issues) · [Changelog](CHANGELOG.md) · [فارسی ↓](#فارسی)

</div>

---

## 📸 Screenshots

| DevRoom IDE — editor, terminal & AI panel | Settings → Updates (silent auto-update) |
| :---: | :---: |
| ![DevRoom main window](docs/screenshots/main-ide.png) | ![Settings — Updates tab](docs/screenshots/settings-updates.png) |
| **"What's new" after an update** | **About DevRoom** |
| ![What's new dialog](docs/screenshots/whats-new.png) | ![About dialog](docs/screenshots/about.png) |

---

## 🌟 What is DevRoom?

**DevRoom** is a desktop **Python IDE** where the AI lives on *your* machine. No cloud account, no API key, no data leaving your computer: DevRoom ships with `llama-server` (from [llama.cpp](https://github.com/ggml-org/llama.cpp)), detects your hardware and runs open **GGUF** models locally on CPU, Vulkan or CUDA.

It is more than a chat box in a sidebar — DevRoom is an **AI-native workspace**:

- a fast Python editor with completion, terminal and debugging,
- an **AI assistant** that streams answers and can edit code inline,
- an **autonomous agent** that can read/write files, run commands, search your code and search the web,
- a **LAN Team** room to code together with CRDT document sync, chat and voice/video,
- a **Project Manager** with a Kanban board,

…and it **updates itself silently** from this repository's GitHub Releases.

> **MADE IN IRAN! · Created by SoloDev** — free and open source, forever.

---

## ✨ Features

### 🤖 Local, offline AI
- Bundled `llama-server` runtimes for **CPU** and **Vulkan** (CUDA backend selectable) — no Python setup needed for end users.
- **Hardware detection** (RAM, CPU cores, GPU/VRAM) with automatic backend recommendation and **auto-tuned load settings** (context size, GPU layers, threads, KV cache, MoE offload, speculative decoding, …).
- **Model manager**: model library folder, registry, one-click load/unload, GGUF inspection and a full “Load Settings” panel.
- **AI assistant panel**: streaming chat, Chat/Editor modes, inline ghost-text suggestions, file context, web search tool.

### 🧠 Agent workspace
- Autonomous tool loop: **file tools** (read/write/list), **shell tools**, **code tools**, **search tools** and **web search** (DuckDuckGo) through a structured tool registry.
- Conversation history, inspector panel, markdown chat view and an agent platform layer (`agent_platform/`) for projects, tasks and scaffolding.

### 👥 Team collaboration over LAN
- **Host or join** a team session on your local network with automatic discovery.
- **CRDT document sync** (pycrdt) so everyone edits the same file live.
- Team **chat**, member presence, **voice/video panels**, permissions, project sync and file transfer.

### 🐍 Python IDE
- PySide6 + Pygments editor with syntax highlighting, line numbers and tabs.
- **Jedi** powered code intelligence, project index, inline assist and command palette.
- Integrated **terminal**, **debugpy** debugging, run configuration and Python file association (“Open with DevRoom” on Windows).

### 🗂 Project manager
- Projects, tasks, statuses and a **Kanban board** with overdue tracking, integrated with the editor and the agent.

### 🎨 Comfort
- **Dark / Light / Auto** themes, **Touch Mode** with a custom on-screen programming keyboard, automatic **backups** (30 days / 500 MB), beginner-friendly error messages.

### 🔄 Silent auto-update
- On every start DevRoom checks this repository's **latest GitHub Release** in the background.
- A newer installer is downloaded to `%APPDATA%\DevRoom\updates`, **verified with SHA-256** (from the release's `checksums.txt`) and installed **silently when DevRoom closes** — per-user install, **no UAC prompt, no wizard, no interruption**.
- On the next launch, the **“What's new”** window shows the release notes once → [details](#-silent-auto-update).

---

## 📥 Download & Install

> **Latest version:** [![Latest release](https://img.shields.io/github/v/release/amirmohammaddowlatkhah-eng/DevRoom?style=flat-square&label=latest&color=89b4fa&cacheSeconds=300)](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/latest) — this badge and link always point to the latest published GitHub Release.

1. Open the [**Releases**](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/latest) page and download **`DevRoom-Setup-<version>.exe`** (and `checksums.txt` if you want to verify it).
2. Run the installer. It installs **per-user** into `%LOCALAPPDATA%\Programs\DevRoom` — no administrator password needed.
3. Launch **DevRoom** from the Start menu or the desktop shortcut.

<details>
<summary><b>Windows SmartScreen warning (unsigned installer)</b></summary>

DevRoom is a free community project and its installer is not code-signed (code-signing certificates are expensive). Windows may show *“Windows protected your PC”* the first time. Click **More info → Run anyway**. You can verify the download yourself:

```powershell
Get-FileHash .\DevRoom-Setup-<version>.exe -Algorithm SHA256
# compare with the hash in checksums.txt from the same release
```

</details>

<details>
<summary><b>System requirements</b></summary>

- **OS:** Windows 10 / 11 (64-bit)
- **Python** is **not** required to run the installer build (it bundles its own runtime)
- **RAM:** 8 GB minimum, 16 GB+ recommended for local models
- **GPU:** optional — Vulkan GPU or CPU works out of the box; bigger models benefit from a capable GPU
- **Models:** bring your own `.gguf` model files (they are never bundled). Put them in `%APPDATA%\DevRoom\models` or pick any folder in **Settings → Models**.

</details>

---

## 🔄 Silent auto-update

DevRoom keeps itself up to date without bothering you.

```text
┌──────────────┐   GET /releases/latest   ┌────────────────────────┐
│ DevRoom      │ ───────────────────────► │ GitHub Releases        │
│ starts       │ ◄─────────────────────── │ tag vX.Y.Z + assets    │
└──────┬───────┘   newer version?         └────────────────────────┘
       │ yes
       ▼
 download DevRoom-Setup-X.Y.Z.exe  ──►  verify SHA-256 (checksums.txt)
       │ ok
       ▼
 staged in %APPDATA%\DevRoom\updates   (nothing is shown to the user)
       │
       │  user closes DevRoom normally
       ▼
 detached helper waits for exit ──► Setup.exe /VERYSILENT ──► relaunch DevRoom
       │
       ▼
 next start: new version ──► “What's new in DevRoom vX.Y.Z” shown once
```

**How it stays safe**

| Protection | What it does |
| --- | --- |
| HTTPS + GitHub Releases API | Updates only ever come from `amirmohammaddowlatkhah-eng/DevRoom`. |
| SHA-256 verification | The installer is hashed while downloading and compared with `checksums.txt` from the same release. A mismatch is deleted and never executed. |
| Checksum required | A release without `checksums.txt` / matching installer is ignored. |
| Verified again at install time | The staged installer is re-hashed before the helper runs it. |
| Drafts & pre-releases ignored | Only the latest stable release is considered. |
| Normal exit only | The update is applied only after DevRoom's event loop ends — never in the middle of your work. |
| Per-user install | Everything lives in `%LOCALAPPDATA%\Programs\DevRoom`, so the silent install needs no admin rights / UAC. |
| Never blocks startup | The check runs in a daemon thread with short timeouts; offline or GitHub errors are only logged to `%APPDATA%\DevRoom\logs`. |
| Fully disable-able | Uncheck **Settings → Updates → Install updates automatically**, or start DevRoom with `--no-update-check`, or set the environment variable `DEVROOM_NO_UPDATE_CHECK=1`. |

**Where do the “What's new” notes come from?**

The body of each **GitHub Release**, which the release workflow fills from [`CHANGELOG.md`](CHANGELOG.md). After an update the notes are stored and shown **once**, on the first launch of the new version. If a release has no body, DevRoom falls back to the `CHANGELOG.md` section bundled inside the app. You can always re-read the notes from **Settings → Updates → “What's new in this version”**.

**Want to test it?** Run DevRoom with `DEVROOM_FORCE_UPDATE=1` from source to exercise the updater against the real GitHub Releases channel.

---

## 🛠 Build from source

Requirements: **Windows 10/11 x64**, **Python 3.13** (3.10+ should work), ~4 GB free disk, internet for the first install.

```powershell
git clone https://github.com/amirmohammaddowlatkhah-eng/DevRoom.git
cd DevRoom
python -m pip install -r requirements.txt
python main.py
```

To build the portable app **and** the installer exactly like CI does:

```powershell
# 1. Get the pinned llama.cpp Windows runtimes (CPU + Vulkan) into resources/
$tag = "b13368"   # same value as LLAMA_CPP_TAG in .github/workflows/release.yml
New-Item -ItemType Directory -Force resources/llama-cpu, resources/llama-vulkan | Out-Null
curl.exe -fsSL -o cpu.zip    "https://github.com/ggml-org/llama.cpp/releases/download/$tag/llama-$tag-bin-win-cpu-x64.zip"
curl.exe -fsSL -o vulkan.zip "https://github.com/ggml-org/llama.cpp/releases/download/$tag/llama-$tag-bin-win-vulkan-x64.zip"
Expand-Archive cpu.zip    resources/llama-cpu    -Force
Expand-Archive vulkan.zip resources/llama-vulkan -Force

# 2. Install Inno Setup 6 (winget or https://jrsoftware.org/isdl.php)
winget install JRSoftware.InnoSetup

# 3. Build! Version comes from app/version.py
python build_devroom_exe.py
```

Outputs (git-ignored, inside `output/`):

| File | Description |
| --- | --- |
| `output/DevRoom/DevRoom.exe` | Portable folder build (PyInstaller **onedir**) |
| `output/DevRoom-Setup-<version>.exe` | Per-user silent-updatable installer (Inno Setup) |

<details>
<summary><b>Overriding the version for a local test build</b></summary>

```powershell
$env:DEVROOM_VERSION = "X.Y.Z"   # any version string for this local test build
python build_devroom_exe.py
```

The environment variable only affects that build; `app/version.py` stays the single source of truth for committed releases.

</details>

Run the updater tests:

```powershell
python -m pytest tests -q
```

---

## 🚀 Releasing a new version

Everything is automated by [`.github/workflows/release.yml`](.github/workflows/release.yml) — pushing a tag builds, verifies and publishes the release that every installed DevRoom will pick up automatically.

### 🛠 Manual release steps

1. **Bump the version** in [`app/version.py`](app/version.py):
   ```python
   APP_VERSION = "X.Y.Z"
   APP_VERSION_NUMERIC = (X, Y, Z, 0)
   ```
   This single file feeds the window title, About dialog, exe metadata, installer version, update channel and asset names.
2. **Write the release notes** in [`CHANGELOG.md`](CHANGELOG.md) under a new `## [X.Y.Z] - YYYY-MM-DD` heading. Use `### Added`, `### Changed`, `### Fixed`, `### Removed`, `### Security`. This text becomes the GitHub Release body and the **“What's new”** window users see after updating.
3. **Commit and tag:**
   ```powershell
   git add -A
   git commit -m "Release vX.Y.Z"
   git tag vX.Y.Z
   git push origin main --follow-tags
   ```
4. **Watch the Actions run** (*Actions → Release*). The workflow:
   - validates that the tag matches `app/version.py` (a mismatch fails the build),
   - downloads the pinned `llama.cpp` CPU + Vulkan runtimes,
   - builds `DevRoom.exe` with PyInstaller and the installer with Inno Setup,
   - writes `checksums.txt` (SHA-256),
   - extracts the `CHANGELOG.md` section for the version and creates the public **GitHub Release** with `DevRoom-Setup-<version>.exe` + `checksums.txt` and marks it **latest**.
5. That's it — installed copies update themselves on their next start/exit cycle.

> **Note:** a release asset must be named exactly `DevRoom-Setup-<version>.exe` and be accompanied by `checksums.txt`; the workflow does both for you.

To refresh the inference engine, bump `LLAMA_CPP_TAG` at the top of the workflow and pick asset names from that llama.cpp release.

---

## 📁 Project structure

```text
DevRoom/
├─ main.py                    # entry point → app.bootstrap.bootstrap()
├─ app/
│  ├─ version.py              # ⭐ single source of truth: version + GitHub channel + tagline
│  ├─ bootstrap.py            # startup: dirs, logging, Qt, window, updater hooks
│  ├─ config.py               # user settings (%APPDATA%/DevRoom/config.json)
│  ├─ constants.py            # paths, UI defaults, enums, event topics
│  └─ updater/                # 🔄 silent auto-update
│     ├─ checker.py           #   GitHub Releases API + version comparison
│     ├─ downloader.py        #   streaming download + SHA-256
│     ├─ installer.py         #   detached PowerShell helper → /VERYSILENT + relaunch
│     ├─ controller.py        #   background thread, staging, apply-on-exit
│     ├─ state.py             #   %APPDATA%/DevRoom/updater_state.json
│     ├─ changelog.py         #   bundled CHANGELOG.md fallback
│     ├─ whats_new.py         #   one-time “What's new” dialog
│     └─ versioning.py        #   SemVer helpers
├─ ui/                        # PySide6 UI: editor, AI panel, agent widgets, team, settings, theme
├─ agent/                     # autonomous agent loop, tools, memory, prompts
├─ agent_platform/            # projects/tasks/scaffolding domain layer
├─ ai/                        # llama-server manager, hardware detection, optimizer, model library
├─ core/                      # workspace, events, file ops, project management
├─ team/                      # LAN host/client, CRDT sync, chat, presence, media, transfer
├─ integrations/              # Windows Explorer “Open with DevRoom”
├─ memory/ · errors/          # storage helpers, logging & friendly error handler
├─ assets/ · resources/       # icons/themes, bundled llama.cpp runtimes (llama-* are git-ignored)
├─ installer/DevRoom.iss      # Inno Setup script (per-user, silent-updatable)
├─ build_devroom_exe.py       # one-command PyInstaller + installer build
├─ CHANGELOG.md               # release notes → GitHub Release body → in-app “What's new”
├─ docs/                      # banner + real screenshots
├─ tests/                     # unit tests (pytest)
└─ .github/workflows/         # release.yml — tag → build → checksums → GitHub Release
```

---

## ❓ FAQ

**Does DevRoom need an internet connection or an API key?**
No. AI runs 100% locally through `llama-server` with GGUF models you provide. Internet is only used for the update check (one small GitHub API request per start) and, optionally, the web-search tool for the agent.

**Where are my settings and data stored?**
`%APPDATA%\DevRoom\` — `config.json`, `models/`, `conversations/`, `backups/`, `logs/`, `updater_state.json`, `updates/`. Nothing is stored inside the program folder, so updates never touch your data.

**I don't want automatic updates. Can I turn them off?**
Yes: **Settings → Updates** (uncheck *Install updates automatically*), or run `DevRoom.exe --no-update-check`, or set `DEVROOM_NO_UPDATE_CHECK=1`. You can still check manually from the same tab.

**I updated manually with the installer. Why didn't I see “What's new”?**
It appears once per version the first time it runs, when the previous version is known (from config or from the updater). Fresh installs don't show it; use **Settings → Updates → What's new in this version** instead.

**Can I update an old install that lives in `Program Files`?**
Yes. The installer is per-user now (`%LOCALAPPDATA%\Programs\DevRoom`) and does not reuse the old folder, so the update lands cleanly in your user profile without UAC. You can uninstall the old Program Files copy afterwards.

**The app is in English — is there a Persian version?**
The interface is English; the README (and the community) is bilingual. Contributions for translations are welcome.

**Antivirus / SmartScreen warns about the installer?**
It is an unsigned PyInstaller app. Verify the SHA-256 against `checksums.txt` (see above) and choose *More info → Run anyway*.

**Is DevRoom really free?**
Yes — GPL-3.0-or-later, free forever. See the license section below.

---

## 🤝 Contributing

Issues and pull requests are welcome! Please:

- open an issue for bugs or feature ideas (attach `%APPDATA%\DevRoom\logs\devroom.log` for crashes),
- run `python -m pytest tests -q` before sending a PR,
- keep the brand and attribution intact (see `NOTICE`) and license contributions as GPL-3.0-or-later.

---

## 📜 License, brand policy & credits

DevRoom is **free and open-source software, forever**, licensed under the **[GNU General Public License v3.0 or later](LICENSE)**.

**You may** use DevRoom for anything (personal, educational, commercial), study it, share it and publish improved versions — always free of charge.

**You may not** (see [`NOTICE`](NOTICE) for the full policy):

- **rebrand** DevRoom — remove or replace the “DevRoom” name, logo, the **“MADE IN IRAN! · Created by SoloDev”** notice, or the license/notice files;
- **claim it as your own** work or present a modified version as the official DevRoom;
- **sell** it, paywall it, or ship a modified version as closed source;
- redirect the updater to an unofficial release channel.

Forks and redistributions must stay under **GPL-3.0-or-later**, keep `LICENSE` and `NOTICE`, and link back to the official repository:
**https://github.com/amirmohammaddowlatkhah-eng/DevRoom**

<div align="center">

**MADE IN IRAN! 🇮🇷 · Created by SoloDev**

Copyright © DevRoom Contributors · GPL-3.0-or-later

</div>

### Third-party acknowledgements

Qt for Python (PySide6, LGPL-3.0) · [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) · Pygments (BSD-2-Clause) · requests (Apache-2.0) · NumPy (BSD-3-Clause) · Jedi/parso (MIT) · Rope (LGPL-3.0) · pydantic (MIT) · pycrdt (MIT) · pywinpty (MIT) · debugpy (MIT) · duckduckgo-search (MIT) · beautifulsoup4 (MIT) · psutil (BSD-3-Clause) · GPUtil (MIT) · PyInstaller (GPL-2.0 with bootloader exception). See each project for details; all third-party components remain the property of their respective authors.

---

<a id="فارسی"></a>

## 🇮🇷 فارسی

<div dir="rtl">

**DevRoom** یک **IDE پایتون هوش‌مصنوعی‌محور** رومیزی برای ویندوز است که هوش مصنوعی آن **کاملاً محلی و آفلاین** روی سیستم خودت اجرا می‌شود (با `llama-server` از llama.cpp و مدل‌های GGUF، بدون نیاز به اینترنت، حساب کاربری یا API Key).

**امکانات اصلی**

- 🤖 **هوش مصنوعی محلی:** تشخیص سخت‌افزار، انتخاب خودکار CPU / Vulkan / CUDA، تنظیم خودکار پارامترهای بارگذاری مدل و مدیریت کتابخانهٔ مدل‌ها
- 🧠 **فضای کاری Agent:** هوش مصنوعی می‌تواند فایل‌ها را بخواند و بنویسد، دستور شل اجرا کند، در کد جست‌وجو کند و در وب جست‌وجو کند
- 👥 **همکاری تیمی در شبکهٔ محلی (LAN):** میزبانی یا عضویت در اتاق تیم، همگام‌سازی زندهٔ سند با CRDT، چت، حضور اعضا و صدا/تصویر
- 📋 **مدیر پروژه:** پروژه‌ها، وظایف و برد کانبان
- 🐍 **IDE پایتون:** ویرایشگر با رنگ‌آمیزی کد، تکمیل خودکار (Jedi)، ترمینال داخلی، دیباگ (debugpy)، پالت دستورات
- 🎨 تم تاریک/روشن، حالت لمسی با کیبورد برنامه‌نویسی روی صفحه، پشتیبان‌گیری خودکار

**🔄 آپدیت خودکار بی‌صدا**

هنگام هر بار باز شدن برنامه، DevRoom در پس‌زمینه **آخرین نسخهٔ منتشرشده در گیت‌هاب** را بررسی می‌کند؛ اگر نسخهٔ جدیدتری باشد، نصب‌کننده را دانلود و **با SHA-256 تأیید** می‌کند و وقتی برنامه را بستی، **کاملاً بی‌صدا** (بدون پنجره، بدون UAC) نصب و دوباره باز می‌شود. اولین بار که نسخهٔ جدید اجرا شد، پنجرهٔ **«تغییرات نسخه»** یک بار نمایش داده می‌شود. متن این تغییرات از توضیحات Release در گیت‌هاب (که از `CHANGELOG.md` ساخته می‌شود) خوانده می‌شود.

برای خاموش‌کردن: **Settings → Updates**، یا اجرای برنامه با `--no-update-check`.

**📥 دانلود و نصب**

از بخش [**Releases**](https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/latest) آخرین نسخه را دانلود کن (نام فایل نصب‌کننده `DevRoom-Setup-<version>.exe` است؛ شمارهٔ نسخه همیشه از همان صفحهٔ Releases خوانده می‌شود). نصب در `%LOCALAPPDATA%\Programs\DevRoom` انجام می‌شود و به دسترسی ادمین نیاز ندارد. اگر ویندوز هشدار SmartScreen داد: *More info → Run anyway*.

**📜 مجوز و قوانین استفاده**

- استفاده، مطالعه، اشتراک‌گذاری و بهبود برنامه **برای همه، همیشه و رایگان** است (مجوز GPL-3.0-or-later).
- **تغییر برند ممنوع است:** حذف یا جایگزینی نام «DevRoom»، لوگو، عبارت **«MADE IN IRAN! · Created by SoloDev»** و فایل‌های مجوز ممنوع است.
- **نمایش به نام خود، فروش برنامه، پشت پرداخت بردن یا انتشار نسخهٔ تغییریافته به‌صورت متن‌بسته ممنوع است.**
- هر نسخهٔ تغییریافته باید با همان مجوز GPL-3.0-or-later، با حفظ `LICENSE` و `NOTICE` و با لینک به مخزن رسمی منتشر شود. جزئیات کامل در فایل [`NOTICE`](NOTICE).

**ساختهٔ SoloDev — MADE IN IRAN! 🇮🇷**

</div>

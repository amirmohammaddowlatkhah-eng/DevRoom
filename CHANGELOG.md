# Changelog

All notable changes to **DevRoom** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and [Semantic Versioning](https://semver.org/). The text of each released
version below is what DevRoom shows in its one-time **"What's new"** window
after a silent auto-update (the Release workflow copies it into the GitHub
Release body, and the updater reads it from there).

## [Unreleased]

_Nothing yet — new features and fixes for the next release go here._

## [0.0.8] - 2026-12-28

### Added

- **Per-model saved load settings**: the Load Settings tab now has a **Save settings for this model** checkbox. Tick it to save the full current load configuration for the selected model and reuse it automatically every time that model is loaded from the Models tab or Command Palette. Presets are isolated per model, updated after a successful fallback load, cleared by **Reset to Auto** or unticking, and never store the API key.
- **Clearer model context in the UI**: the Models tab now shows a prominent **Your selected model is `<model>`.** banner, and Load Settings displays **Configuring load settings for: `<model>`** so it is always clear which model is being edited.
- **Shell command approval gate and read-only whitelist**: every agent shell command now asks for approval before running and shows the exact command, working directory and **Allow once** / **Allow always for this command** / **Deny** choices. Safe read-only commands (`ls`, `cat`, `pwd`, `git status`, `git log`, `echo`, `which`, `python --version` and similar) run automatically. The new `shell_execution_mode` setting supports `always_ask` (default), `whitelist_only` and `deny_all`; **Allow always** stores the command in the project's `.devroom/shell_allowlist.json`, and every decision is logged with its timestamp.
- **External OpenAI-compatible model server**: new `model_server_url` and optional `model_server_api_key` settings let DevRoom use any OpenAI-compatible endpoint instead of the bundled local model. When the URL is set the local `llama-server` is never started, requests go to the normalized `/v1/chat/completions` endpoint, and the API key is sent as `Authorization: Bearer <key>` when present; leaving the URL empty preserves the bundled local model behavior. The Models tab shows a **Local / External** status indicator and a **Test Connection** button that sends a small test request and shows the result.
- **Signed updates with minisign**: the release workflow signs `checksums.txt` with the release minisign key and publishes `checksums.txt.minisig` alongside it. The auto-updater now verifies the signature against the hardcoded public key **before** trusting `checksums.txt`, then verifies the installer's SHA-256; a missing or invalid signature, tampered checksums or a hash mismatch stops the update with a clear error.

### Fixed

- **Unsigned or tampered updates are refused**: the updater rejects releases that are missing `checksums.txt.minisig` or whose checksums signature, trusted comment or installer hash does not verify, and Settings → Updates now shows the specific rejection reason instead of a generic download failure.
- **Model loading and context reliability**: an explicit `cpu` backend is honored, the actual backend is persisted after fallback, learned `kv_offload` is reused, fallback uses a single `--port`, configured-port conflicts are not retried with safer settings, context verification completion is tracked correctly, effective context/RoPE values are persisted with tolerant boolean parsing, the client context cache can be refreshed, and fallback half-context attempts recompute or clear the automatic YaRN scale.
- **Per-model context and settings no longer leak**: editing or pinning the context of one model no longer overwrites the global pinned value, and switching or deselecting models with auto-optimize off restores the shared context/settings instead of carrying another model's custom values into the next load.
- **Manually entered context size is always honored**: the **Context size** field now stays editable while auto-optimize is on, and typing a value immediately locks it for that model so auto-tune and the load refresh can no longer overwrite it. A context entered while auto-optimize is off is kept (and pinned) if auto-optimize is switched back on before loading, and a manual entry made before selecting a model becomes a global pin. When multiple parallel slots are configured explicitly, DevRoom now enables unified KV so llama-server does not divide the requested context across slots (which could turn a requested context into 1024 tokens per request).

## [0.0.5] - 2026-12-28

### Added

- **Manual update in Settings → Updates**: **Check for Updates** now offers an **Update Now!** button when a newer version is available. Clicking it shows a live download progress bar with speed/ETA and clear download → verify → install stages, and when the bar is full displays `Installing new version, please wait.` before closing DevRoom, installing silently with no setup wizard or extra window, and restarting automatically.
- **Resumable, cancellable update downloads**: a **Cancel** button stops the download while keeping the partial `.part` file; the next **Update Now!** resumes with an HTTP `Range` request instead of starting over.
- **Safer and smarter update offer**: release notes can be previewed inline before installing, the security line shows SHA-256 + Windows Authenticode status, and modified existing files are auto-saved before the update restart (new unsaved files pause the restart inline so nothing is lost).
- **Update reminders and retry**: **Remind Me Later** snoozes a version for 24 hours, **Skip This Version** hides it from automatic offers (with **Install Anyway** on a later manual check), mandatory releases omit those options, and failures offer inline **Try Again** plus a **View Update Log** shortcut.
- **Duplicate-download avoidance**: already staged/verified installers for the same version are reused, and optional delta patch assets are detected and reported while the verified full installer remains the silent-install path.
- **Smarter commercial-grade editor**: attribute-aware IntelliSense after `.` (Jedi + local fallback), bracket-pair and identifier-occurrence highlights, smart Enter inside `()[]{}` and after block openers, closing-bracket/quote type-over, empty-pair Backspace, multi-line Tab/Shift+Tab indent/outdent, smart Home, and line editing shortcuts (`Ctrl+/` comment, `Ctrl+D` duplicate, `Alt+↑/↓` move, `Ctrl+Shift+K` delete). Existing editor behavior is preserved; changes are additive.
- **Inline find/replace and editor polish**: a floating Find/Replace overlay (`Ctrl+F`, `Ctrl+H`, `F3`/`Shift+F3`, match case, whole word, Replace and Replace All) highlights every match, the editor right-click menu adds Find/Replace and line operations, function completions insert `()` automatically, and typing a closing bracket dedents to its opening bracket's indentation.
- **Parameter hints (signature help)**: typing `(` or `,` inside a Python call shows a floating Jedi-powered signature popup with the active parameter highlighted, parameter/overload indicators, `Ctrl+Shift+Space` to cycle overloads, and `Esc` to dismiss. It also handles unfinished single-line or multiline calls and appears automatically after accepting a function completion.

### Fixed

- **Skipping or snoozing a pre-release no longer hides its final release**: update deferrals keep the full pre-release identity, so skipping `0.0.8-beta` or snoozing it for 24 hours still offers `0.0.8` when it is published. Release names with a hyphen in their delta assets and pre-release installer matching were also corrected.
- **Manual update checks no longer drop a concurrently staged update**: updater state is now read, changed and saved atomically under one lock, so **Check for Updates** and the background worker cannot overwrite each other's pending installer or check timestamp.
- **Emoji and other non-BMP characters no longer corrupt editor positions**: find/replace, inline completion and signature columns, diagnostics underlines/tooltips, bracket matching, word occurrence highlights, duplicate/move/delete line, comment toggling, and cursor restoration now convert correctly between Qt's UTF-16 cursor positions and Python string indices.
- **Read-only editors stay untouched by smart editing shortcuts**: `Ctrl+/`, duplicate/delete/move line, Tab/Shift+Tab indent/outdent, auto-pair/auto-indent typing, ghost-text and completion insertion now refuse to modify read-only tabs.
- **Editor polish regressions**: smart Home now toggles correctly from the middle of indentation, toggling comments keeps the caret at the same logical position, typing a closing bracket on a whitespace-only line re-indents the whole line (caret anywhere on it) without ever touching lines that contain code, and the release-notes button is disabled when a release has no notes.

## [0.0.4] - 2026-12-27

### Added

- **Safer, smarter AI agent**: three tool permission modes (`Safe` read-only, `Trusted` default, `Full` everything), an append-only JSONL audit log of every tool call (with secret redaction), and per-turn undo checkpoints (**AI → Undo Last Agent Turn**) that restore files created, edited, moved, copied or deleted by a turn. The agent can also search the open project through a local lexical RAG index (`search_knowledge`) and keep long-term per-project notes and decisions (`remember_project`, `recall_project`).
- **Smarter context handling**: the requested context size is now actually applied (with automatic YaRN extrapolation when it exceeds the model's training context), manual RoPE settings are respected with a conflict warning, a KV-cache/weights memory estimate warns when the context does not fit and offers **Fit context to available memory**, and after load the real server context is read from `/props` and shown in the token meter with a warning on mismatch.
- **UI appearance studio (Settings → UI)**: pick a theme from the gallery with live preview (including cancel and restoring defaults), and customize accent color, interface density, corner radius and global UI font size. Editor colors, popups and the AI assistant panel now follow the selected theme.
- **More settings wired into the app**: inline ghost-text delay, backup retention (days, total MB and per-file MB), web search result count / fetch length limit / request timeout, editor options (tab size, word wrap, auto-indent, auto-close pairs, trim trailing whitespace, auto-save and interval, diagnostics), terminal options (font family/size, scrollback, shell, follow workspace) and web search engine.
- **Much more capable AI agent**: new and extended tools for files (`create_file`, `apply_edit`, `edit_file_lines`, `read_file_lines`, `move_path`, `copy_path`, `delete_file`, `make_dir`, `diff_files`, `replace_in_files`, `get_file_info`), project exploration (`find_files`, `search_code` with regex/glob/context lines, `get_project_tree`, `analyze_project`, `get_environment_info`), code (`analyze_code`, `list_symbols`, `find_symbol`, `check_syntax`, `run_tests`, `debug_run`), git (`git_status`, `git_diff`, `git_log`, `git_show`), time (`get_current_time`, `calculate_time`), web (`web_search` with automatic fallback across free search providers, and `web_fetch`), plus project knowledge (`search_knowledge`, `remember_project`, `recall_project`).
- **Model Hub & benchmarking**: a curated GGUF catalog with capability tags and RAM/VRAM requirements, hardware-aware suggestions, resumable downloads with SHA-256 verification, and a tokens/second benchmark in the new System Dashboard.
- **First-run onboarding wizard** (hardware summary, recommended models and disk space) and a **System Dashboard & Diagnostics** dialog with live system/server/queue status and one-click redacted diagnostics bundle export.
- **Structured logs, request/session IDs and history**: log lines carry request/session IDs and are redacted for secrets; model-load and update events are recorded and shown in the dashboard and included in the diagnostics bundle.
- **Secrets & update security**: API keys move to a secret store (Windows Credential Manager when available, DPAPI-encrypted local file fallback, environment override) and are kept out of `config.json`, logs, audit logs and diagnostics. Updates can require a valid Windows Authenticode signature, you can choose the **Stable** or **Beta** channel, and delta patches (`scripts/build_delta_patch.py`) update only changed files after SHA-256 verification.
- **Team shared AI upgrades**: host-shared AI now uses an access token (the configured API key or a per-share token) with automatic client reconnect; team members can share AI chats (**Team → Share Current AI Chat with Team**, browse and import via **Team → Team Shared Chats…**) and queue prompts for the host's shared AI with live queue presence.
- **Request queue & rate limiting**: all llama-server chat calls (streaming and non-streaming) go through a priority queue with configurable concurrency and requests-per-minute limit; live stats appear in the dashboard.
- **Release & developer tooling**: single-source load-plan resolver (`ai/load_plan.py`), CI workflow (ruff, mypy, version/changelog check, build smoke test, tests), pre-commit hooks, issue/PR templates, `scripts/bump_version.py` for SemVer + CHANGELOG automation, `scripts/build_delta_patch.py`, and opt-in real llama-server end-to-end tests (`DEVROOM_LLAMA_E2E=1`).

### Fixed

- **Context size is now actually applied as requested**: the context-size bug and the global/per-model pin handling in the load settings are fixed, YaRN extrapolation is enabled automatically when needed, and manual RoPE settings are no longer silently overridden; a mismatch between the requested and actual server context is reported instead of being hidden.
- **Running a Python file no longer opens DevRoom again**: in the packaged Windows build, **Run Current File** and `python <file>` in the integrated terminal (as well as the agent's `debug_run` tool) now launch a real Python interpreter instead of `DevRoom.exe`, which previously opened a second DevRoom window. DevRoom now finds Python through the `DEVROOM_PYTHON` environment variable, `PATH`, the Windows `py` launcher or common Python install folders, while ignoring the Microsoft Store `WindowsApps` stub.
- **Automatic update checks no longer get stuck on a stale GitHub cache**: DevRoom now fetches `/releases/latest` unconditionally instead of sending the previously saved ETag. GitHub could return `304 Not Modified` for an old ETag after a new release was published, which made the Updates tab keep saying the app was already on the latest version.
- **Silent auto-update now actually installs the downloaded update**: the background update helper was started with a Windows flag combination (`DETACHED_PROCESS`) that made PowerShell exit immediately without running the install script, so the new installer was downloaded and verified but never applied. The helper now starts correctly and installs the update when DevRoom closes.
- **Context compaction no longer loops after every message**: compaction only runs when the model's context window can actually fit DevRoom's system prompt, tool schemas and a short continuation brief. Tiny-context models now show the real context error instead of displaying “Compacting…” repeatedly on every message.

### Changed

- **The agent always stays inside the open project**: relative paths resolve against the project root, every tool rejects paths outside it, and shell commands run inside the project directory.
- **The agent loop no longer stops at the old 30-step limit**; it keeps working until the task is finished or cancelled.
- **More predictable model loading**: the optimizer, Model Manager and load settings now share one pure load-plan resolver for effective context, YaRN, memory estimates and llama-server arguments.
- **Smarter hardware detection and auto-tune**: WMIC output is parsed by column name instead of position, machines with only an integrated GPU are recommended the CPU backend (`ngl 0`), and auto-tune only targets usable GPUs.

## [0.0.1] - 2026-12-24

First public release of **DevRoom — AI-Native Python IDE**. MADE IN IRAN! · Created by SoloDev

### Added

- **AI-native Python IDE** built with PySide6 and QScintilla: a modern, fast, dark/light themed workspace for writing and running Python.
- **Fully local, offline AI** powered by a bundled `llama-server` (GGUF models, automatic CPU / Vulkan / CUDA selection, hardware detection and auto-tuned model load settings).
- **AI assistant panel** with streaming chat, inline code suggestions (ghost text), and an editor mode that answers with code only.
- **Autonomous agent workspace**: the AI can read and write files, run shell commands, search the codebase, search the web (DuckDuckGo), and use a structured tool registry — with its own conversation sidebar, inspector and markdown chat view.
- **Model manager**: model library folder, model registry, one-click loading/unloading and advanced llama.cpp load options.
- **LAN Team collaboration**: host or join a team room on your local network with CRDT document sync (pycrdt), team chat, member presence, voice/video panels and project/file transfer.
- **Project manager**: projects, Kanban-style task board and planning dialogs integrated in the IDE.
- **Python development tools**: intelligent code completion (Jedi), project indexing, integrated terminal, debugger support (debugpy), command palette and Python file association ("Open with DevRoom").
- **Quality-of-life features**: automatic file backups (30 days / 500 MB cap), Touch Mode with an on-screen programming keyboard, theme manager, and beginner-friendly error messages.
- **Silent auto-update**: DevRoom checks GitHub Releases on startup, downloads the latest installer in the background, verifies its SHA-256 checksum and installs it silently when the app closes (per-user install, no UAC prompt). The release notes are shown once on the first launch of the new version.
- **Open source**: licensed under GPL-3.0-or-later, free forever — no rebranding, no selling, no closed-source copies (see `NOTICE`).

[Unreleased]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/compare/v0.0.8...HEAD
[0.0.8]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.8
[0.0.5]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.5
[0.0.4]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.4
[0.0.1]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.1

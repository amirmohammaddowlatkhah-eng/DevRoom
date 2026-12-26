# Changelog

All notable changes to **DevRoom** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and [Semantic Versioning](https://semver.org/). The text of each released
version below is what DevRoom shows in its one-time **"What's new"** window
after a silent auto-update (the Release workflow copies it into the GitHub
Release body, and the updater reads it from there).

## [Unreleased]

_Nothing yet — new features and fixes for the next release go here._

## [0.0.2] - 2026-12-25

### Fixed

- **Running a Python file no longer opens DevRoom again**: in the packaged Windows build, **Run Current File** and `python <file>` in the integrated terminal (as well as the agent's `debug_run` tool) now launch a real Python interpreter instead of `DevRoom.exe`, which previously opened a second DevRoom window. DevRoom now finds Python through the `DEVROOM_PYTHON` environment variable, `PATH`, the Windows `py` launcher or common Python install folders, while ignoring the Microsoft Store `WindowsApps` stub.
- **Automatic update checks no longer get stuck on a stale GitHub cache**: DevRoom now fetches `/releases/latest` unconditionally instead of sending the previously saved ETag. GitHub could return `304 Not Modified` for an old ETag after a new release was published, which made the Updates tab keep saying the app was already on the latest version.
- **Silent auto-update now actually installs the downloaded update**: the background update helper was started with a Windows flag combination (`DETACHED_PROCESS`) that made PowerShell exit immediately without running the install script, so the new installer was downloaded and verified but never applied. The helper now starts correctly and installs the update when DevRoom closes.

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

[Unreleased]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/compare/v0.0.2...HEAD
[0.0.2]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.2
[0.0.1]: https://github.com/amirmohammaddowlatkhah-eng/DevRoom/releases/tag/v0.0.1

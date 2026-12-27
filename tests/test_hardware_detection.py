"""Tests for hardware detection parsing and backend recommendations."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai import hardware  # noqa: E402
from ai.hardware import GPUInfo, HardwareProfile  # noqa: E402


def _profile(*gpus: GPUInfo, ram_gb: float = 3.7) -> HardwareProfile:
    return HardwareProfile(
        total_ram_gb=ram_gb, cpu_cores=2, cpu_threads=4, gpus=list(gpus)
    )


# ── WMIC CSV parsing ────────────────────────────────────────────────────
def test_wmic_parser_skips_header_and_uses_named_columns(monkeypatch):
    sample = (
        "\r\n"
        "Node,AdapterRAM,Name\r\n"
        "DESKTOP-ABC,1987069952,Intel(R) UHD Graphics\r\n"
        "\r\n"
    )
    monkeypatch.setattr(hardware.os, "name", "nt")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: sample)

    gpus = hardware._detect_windows_wmic()
    assert len(gpus) == 1
    assert gpus[0].name == "Intel(R) UHD Graphics"
    assert gpus[0].vendor == "intel"
    assert gpus[0].vram_gb == 1987069952 / (1024 ** 3)

    names = [g.name for g in gpus]
    assert "AdapterRAM" not in names
    assert "1987069952" not in names
    assert "Node" not in names


def test_wmic_parser_handles_header_only_and_reordered_columns(monkeypatch):
    monkeypatch.setattr(hardware.os, "name", "nt")

    monkeypatch.setattr(
        subprocess, "check_output", lambda *a, **k: "Node,AdapterRAM,Name\r\n"
    )
    assert hardware._detect_windows_wmic() == []

    sample = (
        "Node,Name,AdapterRAM\r\n"
        "PC,\"NVIDIA GeForce RTX 3060, Laptop GPU\",6442450944\r\n"
    )
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: sample)
    gpus = hardware._detect_windows_wmic()
    assert len(gpus) == 1
    assert gpus[0].name == "NVIDIA GeForce RTX 3060, Laptop GPU"
    assert gpus[0].vendor == "nvidia"
    assert gpus[0].vram_gb == 6442450944 / (1024 ** 3)


# ── backend recommendation and auto-tune summary ────────────────────────
def test_integrated_only_machine_recommends_cpu(monkeypatch):
    monkeypatch.setattr(hardware, "_any_backend_installed", lambda: True)
    hw = _profile(GPUInfo("Intel(R) UHD Graphics", "intel", 1.85))

    assert hw.tuning_gpus == []
    assert hw.recommended_backend().value == "cpu"


def test_discrete_gpu_still_recommends_its_backend(monkeypatch):
    monkeypatch.setattr(hardware, "_any_backend_installed", lambda: True)
    monkeypatch.setattr(
        hardware, "_backend_binary_exists", lambda b: b.value == "vulkan"
    )
    amd = _profile(GPUInfo("AMD Radeon RX 7600", "amd", 8.0, free_vram_gb=6.5))

    assert [g.name for g in amd.tuning_gpus] == ["AMD Radeon RX 7600"]
    assert amd.recommended_backend().value == "vulkan"


def test_summary_uses_cpu_when_gpu_is_only_integrated():
    from ai.optimizer import LlamaParams, summarize_auto_tune

    hw = _profile(GPUInfo("Intel(R) UHD Graphics", "intel", 1.85))
    text = summarize_auto_tune(LlamaParams(n_ctx=4096, n_gpu_layers=0, n_threads=1), hw)
    assert "Auto-tuned for CPU / 3.7 GB RAM" in text
    assert "Intel" not in text and "GPUs)" not in text


def test_summary_counts_only_usable_gpus(monkeypatch):
    from ai.optimizer import LlamaParams, summarize_auto_tune

    monkeypatch.setattr(hardware, "_any_backend_installed", lambda: True)
    # A discrete NVIDIA card needs a CUDA or Vulkan server binary to be usable.
    # Stub the binary lookup so the test does not depend on whether the
    # downloaded runtimes happen to exist in the checkout (e.g. on CI).
    monkeypatch.setattr(hardware, "_backend_binary_exists", lambda b: b.value == "vulkan")
    hw = _profile(
        GPUInfo("Intel(R) UHD Graphics", "intel", 1.85),
        GPUInfo("NVIDIA GeForce RTX 4060", "nvidia", 8.0, free_vram_gb=7.0),
    )
    text = summarize_auto_tune(LlamaParams(n_ctx=4096, n_gpu_layers=999, n_threads=4), hw)
    assert "Auto-tuned for NVIDIA GeForce RTX 4060 (8.0 GB VRAM, 7.0 GB free)" in text
    assert "GPUs" not in text and "Intel" not in text

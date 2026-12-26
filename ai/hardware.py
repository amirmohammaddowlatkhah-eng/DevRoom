"""
Hardware detection for automatic model recommendations.
Detects RAM, CPU, all GPUs (name & real VRAM without the 4GB uint32 cap),
and recommends a backend.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import platform
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import psutil

from app.constants import (
    LLAMA_CPU_EXE,
    LLAMA_CUDA_EXE,
    LLAMA_VULKAN_EXE,
    Backend,
)

logger = logging.getLogger(__name__)

_FOUR_GB_BYTES = 4 * 1024 ** 3

# Minimum VRAM (GB) for a discrete GPU to be worth offloading to.
_MIN_USABLE_VRAM_GB = 1.5

# Runtime memory reserved on top of weights + KV cache for the inference
# backend (driver / compute buffers / context). Vulkan is the primary backend
# for AMD GPUs, so its (smaller) overhead is tuned for AMD/Vulkan first.
BACKEND_VRAM_OVERHEAD_GB: dict[str, float] = {
    "cuda": 1.0,
    "rocm": 0.8,
    "vulkan": 0.6,
    "cpu": 0.0,
}

# How long GPU memory counters are cached (seconds) to avoid spawning
# PowerShell / nvidia-smi repeatedly in quick succession.
_GPU_USAGE_TTL = 3.0
_gpu_usage_cache: tuple[float, list[float]] = (0.0, [])
_last_refresh_ts: float = 0.0


@dataclass
class GPUInfo:
    name: str
    vendor: str           # "nvidia" | "amd" | "intel" | "unknown"
    vram_gb: float
    free_vram_gb: float = 0.0  # measured free/available VRAM when available


def _backend_binary_exists(backend: Backend) -> bool:
    """Return True if the llama-server binary for a backend is installed."""
    mapping = {
        Backend.CUDA: LLAMA_CUDA_EXE,
        Backend.VULKAN: LLAMA_VULKAN_EXE,
        Backend.CPU: LLAMA_CPU_EXE,
    }
    path = mapping.get(backend)
    try:
        return bool(path is not None and Path(path).exists())
    except OSError:
        return False


def _is_integrated_gpu(gpu: GPUInfo) -> bool:
    """Best-effort detection of integrated GPUs (iGPU / APU) that share system RAM."""
    low = (gpu.name or "").strip().lower()
    if not low:
        return False
    discrete_markers = (
        "geforce", "rtx", "gtx", "quadro", "tesla", "titan",
        "rx ", "radeon pro", "radeon vii", "vega 56", "vega 64",
        "instinct", "fury", "arc a", "arc b", "arc pro",
    )
    if any(marker in low for marker in discrete_markers):
        return False
    integrated_markers = (
        "radeon(tm) graphics", "radeon graphics", "radeon vega",
        "vega 8", "vega 7", "vega 6", "vega 3",
        "radeon 610m", "radeon 660m", "radeon 680m", "radeon 740m",
        "radeon 760m", "radeon 780m", "radeon 840m", "radeon 860m",
        "radeon 880m", "radeon 890m",
        "intel(r) uhd", "intel(r) hd", "intel uhd", "intel hd",
        "iris", "hd graphics", "uhd graphics",
        "microsoft basic display", "microsoft basic render", "llvmpipe",
        "raphael", "renoir", "cezanne", "rembrandt", "picasso",
        "lucienne", "barcelo", "strix", "krackan", "phoenix",
    )
    if any(marker in low for marker in integrated_markers):
        return True
    if gpu.vram_gb <= 0.6 and gpu.vendor in ("amd", "intel"):
        return True
    return False


def _any_backend_installed() -> bool:
    """True if at least one llama-server binary exists on disk."""
    return any(
        _backend_binary_exists(b)
        for b in (Backend.VULKAN, Backend.CUDA, Backend.CPU)
    )


def _gpu_backend_available(gpu: GPUInfo) -> bool:
    """True if a llama-server backend for this GPU's vendor is installed.

    AMD / Intel GPUs run on Vulkan; NVIDIA runs on CUDA (or Vulkan). When no
    llama-server binaries are installed at all (e.g. a source checkout before
    setup) we skip this filter so tuning logic stays usable.
    """
    if not _any_backend_installed():
        return True
    vendor = (gpu.vendor or "").strip().lower()
    if vendor == "nvidia":
        return _backend_binary_exists(Backend.CUDA) or _backend_binary_exists(Backend.VULKAN)
    if vendor in ("amd", "intel"):
        return _backend_binary_exists(Backend.VULKAN)
    return False


def _gpu_is_usable(gpu: GPUInfo) -> bool:
    """Whether a GPU should be used for inference at all.

    Excludes integrated GPUs, very weak cards and GPUs whose backend binary is
    not installed. This keeps AMD iGPUs (Radeon Graphics / Vega APUs) from
    being counted against a discrete Radeon card.
    """
    if _is_integrated_gpu(gpu):
        return False
    if float(gpu.vram_gb or 0.0) < _MIN_USABLE_VRAM_GB:
        return False
    return _gpu_backend_available(gpu)


def _backend_for_gpu(gpu: GPUInfo) -> Backend:
    vendor = (gpu.vendor or "").strip().lower()
    if vendor == "nvidia":
        if _backend_binary_exists(Backend.CUDA):
            return Backend.CUDA
        if _backend_binary_exists(Backend.VULKAN):
            return Backend.VULKAN
        return Backend.CUDA
    if vendor in ("amd", "intel"):
        return Backend.VULKAN
    return Backend.CPU


def runtime_overhead_gb(gpu: GPUInfo, backend: Optional[Backend | str] = None) -> float:
    """Reserve memory for driver context + compute buffers on one GPU."""
    if backend is None or backend == "" or str(backend).lower() == Backend.AUTO.value:
        b = _backend_for_gpu(gpu)
    elif isinstance(backend, Backend):
        b = backend
    else:
        try:
            b = Backend(str(backend).lower())
        except ValueError:
            b = _backend_for_gpu(gpu)
    overhead = BACKEND_VRAM_OVERHEAD_GB.get(b.value, 0.5)
    # Never reserve more than a quarter of the card's baseline budget.
    base = gpu.free_vram_gb * 0.92 if gpu.free_vram_gb > 0 else gpu.vram_gb * 0.88
    if overhead > 0 and base > 0:
        overhead = min(overhead, base * 0.25)
    return max(0.0, overhead)


def usable_vram_for_gpu(gpu: GPUInfo, backend: Optional[Backend | str] = None) -> float:
    """Usable VRAM for one GPU: measured free memory (preferred) minus overhead."""
    if gpu.free_vram_gb and gpu.free_vram_gb > 0:
        base = gpu.free_vram_gb * 0.92
    else:
        base = gpu.vram_gb * 0.88
    return max(0.0, base - runtime_overhead_gb(gpu, backend))


@dataclass
class HardwareProfile:
    total_ram_gb: float
    cpu_cores: int
    cpu_threads: int
    gpus: list[GPUInfo]
    cpu_name: str = ""
    available_ram_gb: float = 0.0  # measured available RAM when > 0
    cpu_features: list[str] = field(default_factory=list)  # e.g. ["avx2", "avx512f"]
    cpu_perf_cores: int = 0   # performance cores on hybrid CPUs (0 = not hybrid)
    cpu_eff_cores: int = 0    # efficiency cores on hybrid CPUs

    @property
    def tuning_gpus(self) -> list[GPUInfo]:
        """GPUs actually worth using for inference.

        Excludes iGPUs, very weak cards (< 1.5 GB) and GPUs whose backend
        binary is missing. For AMD that means only discrete Radeon cards are
        used when the Vulkan llama-server binary exists.
        """
        if not self.gpus:
            return []
        return [g for g in self.gpus if _gpu_is_usable(g)]

    @property
    def primary_gpu(self) -> Optional[GPUInfo]:
        tuning = self.tuning_gpus
        if tuning:
            return tuning[0]
        return self.gpus[0] if self.gpus else None

    @property
    def total_vram_gb(self) -> float:
        return sum(g.vram_gb for g in self.gpus)

    @property
    def tuning_vram_gb(self) -> float:
        return sum(g.vram_gb for g in self.tuning_gpus)

    @property
    def tuning_free_vram_gb(self) -> float:
        return sum(g.free_vram_gb for g in self.tuning_gpus if g.free_vram_gb > 0)

    def gpu_usable_vram_gb(self, gpu: GPUInfo, backend: Optional[Backend | str] = None) -> float:
        return usable_vram_for_gpu(gpu, backend)

    def gpu_runtime_overhead_gb(self, gpu: GPUInfo, backend: Optional[Backend | str] = None) -> float:
        return runtime_overhead_gb(gpu, backend)

    @property
    def usable_vram_gb(self) -> float:
        """Total usable VRAM of the tuning GPUs (free memory if measured)."""
        return sum(self.gpu_usable_vram_gb(g) for g in self.tuning_gpus)

    @property
    def usable_ram_gb(self) -> float:
        """Memory usable by the model, preferring measured available RAM."""
        if self.available_ram_gb and self.available_ram_gb > 0:
            return max(0.5, self.available_ram_gb * 0.90)
        return max(0.5, self.total_ram_gb * 0.68)

    @property
    def recommended_threads(self) -> int:
        """CPU threads for generation: P-cores only on hybrid CPUs."""
        if self.cpu_perf_cores > 0 and self.cpu_eff_cores > 0:
            return max(1, int(self.cpu_perf_cores))
        cores = max(1, int(self.cpu_cores or 1))
        return max(1, cores - 1)

    def recommended_backend(self) -> Backend:
        """Pick the best backend whose binary is actually available.

        AMD / Intel GPUs use Vulkan; NVIDIA uses CUDA when the CUDA binary is
        installed and falls back to Vulkan otherwise.
        """
        # Only GPUs that are actually usable for inference count. Integrated /
        # very weak GPUs (e.g. Intel UHD) stay on CPU, so they must not make the
        # recommended backend look like a GPU backend.
        tuning = self.tuning_gpus
        if not tuning:
            return Backend.CPU
        vendors = {g.vendor for g in tuning}
        if "nvidia" in vendors:
            preferred = Backend.CUDA
        elif "amd" in vendors or "intel" in vendors:
            preferred = Backend.VULKAN
        else:
            preferred = Backend.CPU

        if preferred == Backend.CPU:
            return Backend.CPU
        if _backend_binary_exists(preferred):
            return preferred

        if preferred == Backend.CUDA:
            fallbacks = (Backend.VULKAN, Backend.CPU)
        else:
            # AMD target: Vulkan is primary; CPU is the only safe fallback.
            fallbacks = (Backend.CPU, Backend.CUDA)
        for candidate in fallbacks:
            if _backend_binary_exists(candidate):
                return candidate
        return preferred


def _classify_vendor(name: str) -> str:
    low = (name or "").lower()
    if any(k in low for k in ("nvidia", "geforce", "quadro", "rtx", "gtx", "tesla")):
        return "nvidia"
    if any(k in low for k in ("amd", "radeon", "rx ", "vega")):
        return "amd"
    if any(k in low for k in ("intel", "arc ", "iris", "uhd", "hd graphics")):
        return "intel"
    return "unknown"


def _normalize_gpu_key(name: str) -> str:
    return " ".join((name or "").lower().split())


def _merge_gpus(primary: list[GPUInfo], secondary: list[GPUInfo]) -> list[GPUInfo]:
    """
    Merge GPU lists while avoiding the 4GB Win32 AdapterRAM overflow cap.
    If an existing entry is stuck around ~4.0 GB (or 0) and a newer source provides
    a higher valid VRAM reading, prefer the higher accurate value.
    """
    merged: dict[str, GPUInfo] = {}
    order: list[str] = []

    for gpu in primary + secondary:
        clean_name = (gpu.name or "").strip()
        if not clean_name:
            continue
        key = _normalize_gpu_key(clean_name)
        vendor = gpu.vendor if gpu.vendor != "unknown" else _classify_vendor(clean_name)
        vram = max(0.0, float(gpu.vram_gb or 0.0))
        free = max(0.0, float(getattr(gpu, "free_vram_gb", 0.0) or 0.0))

        if key not in merged:
            merged[key] = GPUInfo(
                name=clean_name, vendor=vendor, vram_gb=vram, free_vram_gb=free
            )
            order.append(key)
        else:
            existing = merged[key]
            if existing.vendor == "unknown" and vendor != "unknown":
                existing.vendor = vendor

            existing_is_4gb_cap = 3.95 <= existing.vram_gb <= 4.05
            if existing.vram_gb <= 0.01 and vram > 0:
                existing.vram_gb = vram
            elif existing_is_4gb_cap and vram > 4.05:
                existing.vram_gb = vram
            elif vram > existing.vram_gb and not (vram > 128 and existing.vram_gb > 0):
                existing.vram_gb = vram
            if free > 0:
                existing.free_vram_gb = free
            if existing.free_vram_gb > existing.vram_gb and existing.vram_gb > 0:
                existing.free_vram_gb = existing.vram_gb

    return [merged[k] for k in order]


def _detect_nvidia_smi() -> list[GPUInfo]:
    """Detect all NVIDIA GPUs and exact total/free VRAM via nvidia-smi."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return []

    return _parse_nvidia_smi_output(out)


def _parse_nvidia_smi_output(out: str) -> list[GPUInfo]:
    gpus: list[GPUInfo] = []
    for line in (out or "").strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0]:
            try:
                total_mb = float(parts[1])
            except ValueError:
                total_mb = 0.0
            free_mb = 0.0
            if len(parts) >= 3:
                try:
                    free_mb = float(parts[2])
                except ValueError:
                    free_mb = 0.0
            gpus.append(
                GPUInfo(
                    name=parts[0],
                    vendor="nvidia",
                    vram_gb=total_mb / 1024.0,
                    free_vram_gb=max(0.0, free_mb / 1024.0),
                )
            )
    return gpus


def _detect_gputil() -> list[GPUInfo]:
    """Fallback NVIDIA detector via GPUtil if installed."""
    try:
        import GPUtil  # type: ignore[import-not-found]
        devices = GPUtil.getGPUs()
    except Exception:  # noqa: BLE001
        return []

    gpus: list[GPUInfo] = []
    for dev in devices or []:
        name = getattr(dev, "name", "") or ""
        mem_total = getattr(dev, "memoryTotal", 0.0) or 0.0
        mem_free = getattr(dev, "memoryFree", 0.0) or 0.0
        if name:
            gpus.append(
                GPUInfo(
                    name=name,
                    vendor="nvidia",
                    vram_gb=float(mem_total) / 1024.0,
                    free_vram_gb=float(mem_free) / 1024.0,
                )
            )
    return gpus


def _detect_windows_registry_64bit() -> list[GPUInfo]:
    """
    Read 64-bit VRAM size (HardwareInformation.qwMemorySize) from Windows display
    adapter class keys to bypass the 4GB uint32 AdapterRAM truncation.
    """
    if os.name != "nt":
        return []

    try:
        import winreg
    except ImportError:
        return []

    base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    gpus: list[GPUInfo] = []

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as root_key:
            sub_count, _, _ = winreg.QueryInfoKey(root_key)
            for idx in range(sub_count):
                try:
                    sub_name = winreg.EnumKey(root_key, idx)
                    if not sub_name[:4].isdigit():
                        continue
                    with winreg.OpenKey(root_key, sub_name) as dev_key:
                        try:
                            desc, _ = winreg.QueryValueEx(dev_key, "DriverDesc")
                        except OSError:
                            continue
                        name = str(desc or "").strip()
                        if not name:
                            continue

                        vram_bytes = 0.0
                        for val_name in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                raw_val, _ = winreg.QueryValueEx(dev_key, val_name)
                                if isinstance(raw_val, (int, float)) and raw_val > 0:
                                    vram_bytes = float(raw_val)
                                    break
                                if isinstance(raw_val, (bytes, bytearray)) and len(raw_val) in (4, 8):
                                    parsed = int.from_bytes(raw_val, byteorder="little", signed=False)
                                    if parsed > 0:
                                        vram_bytes = float(parsed)
                                        break
                            except OSError:
                                continue

                        vram_gb = vram_bytes / (1024 ** 3) if vram_bytes > 0 else 0.0
                        gpus.append(
                            GPUInfo(name=name, vendor=_classify_vendor(name), vram_gb=max(0.0, vram_gb))
                        )
                except OSError:
                    continue
    except OSError:
        return []

    return gpus


def _detect_windows_cim() -> list[GPUInfo]:
    """Detect all GPUs on Windows via PowerShell CIM."""
    if os.name != "nt":
        return []

    ps_cmd = (
        "Get-CimInstance -ClassName Win32_VideoController | "
        "Select-Object Name, AdapterRAM | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            stderr=subprocess.DEVNULL,
            timeout=8,
            text=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return []

    raw = out.strip()
    if not raw:
        return []

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []

    items = data if isinstance(data, list) else [data]
    gpus: list[GPUInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = (item.get("Name") or "").strip()
        if not name:
            continue
        ram_bytes = item.get("AdapterRAM")
        try:
            vram_gb = float(ram_bytes) / (1024 ** 3) if ram_bytes is not None else 0.0
        except (TypeError, ValueError):
            vram_gb = 0.0
        gpus.append(GPUInfo(name=name, vendor=_classify_vendor(name), vram_gb=max(0.0, vram_gb)))
    return gpus


def _detect_windows_wmic() -> list[GPUInfo]:
    """Legacy Windows fallback via wmic."""
    if os.name != "nt":
        return []

    try:
        out = subprocess.check_output(
            ["wmic", "path", "win32_VideoController", "get", "name,AdapterRAM", "/format:csv"],
            stderr=subprocess.DEVNULL,
            timeout=6,
            text=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        return []

    # WMIC CSV columns are locale/version dependent: on Windows 11 the row is
    # "Node,AdapterRAM,Name" (Node = computer name), so header names must drive
    # the parse. The header itself is never a GPU row.
    rows = [
        row for row in csv.reader(io.StringIO(out))
        if any(str(cell).strip() for cell in row)
    ]
    if not rows:
        return []

    header = [cell.strip().lower() for cell in rows[0]]
    name_idx: Optional[int] = None
    ram_idx: Optional[int] = None
    if "name" in header and "adapterram" in header:
        name_idx = header.index("name")
        ram_idx = header.index("adapterram")
        data_rows = rows[1:]
    else:
        # Header-less output fallback: legacy "Node,AdapterRAM,Name" layout.
        data_rows = rows

    gpus: list[GPUInfo] = []
    for parts in data_rows:
        if not parts:
            continue
        if name_idx is not None and ram_idx is not None:
            if max(name_idx, ram_idx) >= len(parts):
                continue
            name = parts[name_idx].strip()
            vram_raw = parts[ram_idx].strip()
        else:
            if len(parts) < 3:
                continue
            name = parts[-1].strip()
            vram_raw = parts[-2].strip()
        if not name or name.lower() in ("name", "adapterram", "node"):
            continue
        try:
            vram_gb = float(vram_raw) / (1024 ** 3) if vram_raw else 0.0
        except (TypeError, ValueError):
            vram_gb = 0.0
        gpus.append(GPUInfo(name=name, vendor=_classify_vendor(name), vram_gb=max(0.0, vram_gb)))
    return gpus


def _detect_linux_drm() -> list[GPUInfo]:
    """Detect GPUs and VRAM on Linux via /sys/class/drm when available."""
    if os.name == "nt":
        return []

    drm_root = Path("/sys/class/drm")
    if not drm_root.exists():
        return []

    gpus: list[GPUInfo] = []
    for card in sorted(drm_root.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        device_dir = card / "device"
        if not device_dir.exists():
            continue

        name = ""
        for label_file in (device_dir / "label", device_dir / "uevent"):
            if label_file.exists():
                try:
                    txt = label_file.read_text(encoding="utf-8", errors="ignore")
                    for line in txt.splitlines():
                        if line.startswith("PCI_ID=") or len(txt.splitlines()) == 1:
                            name = line.split("=", 1)[-1].strip()
                            if name:
                                break
                except OSError:
                    pass
            if name:
                break

        if not name:
            name = f"GPU ({card.name})"

        vram_gb = 0.0
        used_gb = 0.0
        for vram_file in (device_dir / "mem_info_vram_total", device_dir / "vram_total"):
            if vram_file.exists():
                try:
                    raw_bytes = float(vram_file.read_text(encoding="utf-8", errors="ignore").strip())
                    vram_gb = raw_bytes / (1024 ** 3)
                    break
                except (OSError, ValueError):
                    pass
        for used_file in (device_dir / "mem_info_vram_used", device_dir / "vram_used"):
            if used_file.exists():
                try:
                    raw_bytes = float(used_file.read_text(encoding="utf-8", errors="ignore").strip())
                    used_gb = raw_bytes / (1024 ** 3)
                    break
                except (OSError, ValueError):
                    pass
        free_gb = max(0.0, vram_gb - used_gb) if vram_gb > 0 and used_gb > 0 else 0.0

        gpus.append(
            GPUInfo(
                name=name,
                vendor=_classify_vendor(name),
                vram_gb=max(0.0, vram_gb),
                free_vram_gb=free_gb,
            )
        )

    return gpus


# ── CPU detection ────────────────────────────────────────────────────────
def _detect_cpu_name() -> str:
    """Best-effort CPU model name (registry on Windows, /proc/cpuinfo on Linux)."""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if str(name or "").strip():
                    return " ".join(str(name).split())
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[-1].strip()
        except OSError:
            pass
    return (platform.processor() or "").strip()


def _detect_cpu_features() -> list[str]:
    """Detect AVX / AVX2 / AVX-512F support for the CPU."""
    features: list[str] = []
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            # PF_* constants from winnt.h
            checks = (
                (39, "avx"),
                (40, "avx2"),
                (41, "avx512f"),
            )
            for code, label in checks:
                try:
                    if kernel32.IsProcessorFeaturePresent(code):
                        features.append(label)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore")
            flags = ""
            for line in text.splitlines():
                if line.lower().startswith("flags"):
                    flags = line.split(":", 1)[-1].lower()
                    break
            tokens = set(flags.split())
            if "avx" in tokens:
                features.append("avx")
            if "avx2" in tokens:
                features.append("avx2")
            if "avx512f" in tokens:
                features.append("avx512f")
        except OSError:
            pass
    return features


def _detect_hybrid_cores() -> tuple[int, int]:
    """Detect Intel P/E hybrid core counts on Windows.

    Returns (performance_cores, efficiency_cores). Returns (0, 0) on
    non-hybrid CPUs or when the information is unavailable.
    """
    if os.name != "nt":
        return 0, 0
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        get_process = kernel32.GetCurrentProcess
        get_process.restype = wintypes.HANDLE
        get_info = kernel32.GetSystemCpuSetInformation
        get_info.argtypes = [
            ctypes.c_void_p,
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
            wintypes.HANDLE,
            wintypes.ULONG,
        ]
        get_info.restype = wintypes.BOOL

        process = get_process()
        length = wintypes.ULONG(0)
        get_info(None, 0, ctypes.byref(length), process, 0)
        if length.value == 0:
            return 0, 0
        buf = ctypes.create_string_buffer(length.value)
        if not get_info(ctypes.byref(buf), length.value, ctypes.byref(length), process, 0):
            return 0, 0
        raw = buf.raw[: length.value]
        import struct as _struct

        p_cores: set[tuple[int, int]] = set()
        e_cores: set[tuple[int, int]] = set()
        offset = 0
        while offset + 8 <= len(raw):
            size, typ = _struct.unpack_from("<II", raw, offset)
            if size < 8:
                break
            if typ == 0 and size >= 32 and offset + 32 <= len(raw):
                # SYSTEM_CPU_SET_INFORMATION.CpuSet layout:
                # Id(4) Group(2) Logical(1) Core(1) LLC(1) NUMA(1) Efficiency(1) ...
                group = _struct.unpack_from("<H", raw, offset + 8 + 4)[0]
                core_index = raw[offset + 8 + 7]
                efficiency_class = raw[offset + 8 + 10]
                if efficiency_class == 0:
                    p_cores.add((group, core_index))
                else:
                    e_cores.add((group, core_index))
            offset += size
        if p_cores and e_cores:
            return len(p_cores), len(e_cores)
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


# ── AMD / Vulkan free VRAM detection ─────────────────────────────────────
def _collect_vram_pairs(data) -> list[tuple[float, float]]:
    """Pull (total_gb, free_gb) pairs out of rocm-smi / amd-smi JSON output."""
    pairs: list[tuple[float, float]] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            total = None
            used = None
            for k, v in node.items():
                kl = str(k).lower()
                if not isinstance(v, (int, float, str)) or isinstance(v, bool):
                    continue
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv <= 0:
                    continue
                is_vram = "vram" in kl or "memory" in kl
                if "total" in kl and (is_vram or kl in ("total", "vram_total", "total_vram")):
                    total = fv
                elif "used" in kl and (is_vram or kl in ("used", "vram_used", "used_vram")):
                    used = fv
            if total and total > 1024 and used is not None:
                pairs.append((total / (1024 ** 3), max(0.0, (total - used) / (1024 ** 3))))
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    try:
        walk(data)
    except Exception:  # noqa: BLE001
        pass
    return pairs


def _detect_amd_smi_pairs() -> list[tuple[float, float]]:
    """Query AMD VRAM total/free via rocm-smi or amd-smi when installed."""
    commands = (
        ["rocm-smi", "--showmeminfo", "vram", "--json"],
        ["amd-smi", "metric", "--json"],
    )
    for cmd in commands:
        try:
            out = subprocess.check_output(
                cmd, stderr=subprocess.DEVNULL, timeout=5, text=True
            )
        except (FileNotFoundError, subprocess.SubprocessError, OSError):
            continue
        raw = (out or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        pairs = _collect_vram_pairs(data)
        if pairs:
            return pairs
    return []


def _detect_windows_gpu_adapter_usage(refresh: bool = False) -> list[float]:
    """Per-adapter dedicated GPU memory usage (bytes) from Windows perf counters.

    Works for every WDDM driver (AMD, Intel, NVIDIA) without vendor tools.
    Returns a list of per-adapter usage values in bytes.
    """
    global _gpu_usage_cache
    now = time.time()
    if not refresh and (now - _gpu_usage_cache[0]) < _GPU_USAGE_TTL:
        return list(_gpu_usage_cache[1])
    usages: list[float] = []
    if os.name == "nt":
        ps_cmd = (
            "Get-CimInstance -ClassName "
            "Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory "
            "| Select-Object Name,DedicatedUsage | ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                stderr=subprocess.DEVNULL,
                timeout=8,
                text=True,
            )
            raw = (out or "").strip()
            if raw:
                data = json.loads(raw)
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    try:
                        val = float(item.get("DedicatedUsage") or 0.0)
                    except (TypeError, ValueError):
                        val = 0.0
                    if val > 0:
                        usages.append(val)
        except Exception:  # noqa: BLE001
            pass
    _gpu_usage_cache = (now, list(usages))
    return usages


def _apply_amd_vram_pairs(gpus: list[GPUInfo], pairs: list[tuple[float, float]]) -> None:
    targets = [g for g in gpus if g.vendor == "amd" and not _is_integrated_gpu(g)]
    if not pairs or not targets:
        return
    if len(targets) == 1:
        total, free = max(pairs, key=lambda p: p[0])
        g = targets[0]
        if g.vram_gb <= 0:
            g.vram_gb = total
        g.free_vram_gb = max(0.0, min(g.vram_gb, free))
        return
    if len(pairs) == len(targets):
        for g, (total, free) in zip(
            sorted(targets, key=lambda x: -x.vram_gb),
            sorted(pairs, key=lambda p: -p[0]),
        ):
            if g.vram_gb <= 0:
                g.vram_gb = total
            g.free_vram_gb = max(0.0, min(g.vram_gb, free))


def _apply_windows_counter_free_vram(gpus: list[GPUInfo], refresh: bool = False) -> None:
    """Estimate free VRAM on Windows for AMD/Intel (and other WDDM) GPUs."""
    targets = [
        g for g in gpus
        if g.free_vram_gb <= 0
        and not _is_integrated_gpu(g)
        and g.vendor in ("amd", "intel")
    ]
    if not targets:
        return
    usages = _detect_windows_gpu_adapter_usage(refresh=refresh)
    if not usages:
        return
    if len(targets) == 1:
        g = targets[0]
        if g.vram_gb <= 0:
            return
        # Conservative: sum of all adapters' dedicated usage (the display may be
        # driven by an iGPU, whose usage is usually tiny).
        used_gb = sum(usages) / (1024 ** 3)
        g.free_vram_gb = max(0.0, g.vram_gb - used_gb)
    elif len(usages) == len(targets):
        usages_gb = sorted((u / (1024 ** 3) for u in usages), reverse=True)
        for g, used_gb in zip(sorted(targets, key=lambda x: -x.vram_gb), usages_gb):
            if g.vram_gb > 0:
                g.free_vram_gb = max(0.0, g.vram_gb - used_gb)


def refresh_hardware_memory(
    hw: HardwareProfile,
    *,
    force: bool = True,
    min_interval: float = 10.0,
) -> HardwareProfile:
    """Refresh measured free RAM / free VRAM on an existing hardware profile.

    Call this right before auto-tuning or starting llama-server so memory that
    was taken by the browser/IDE/other apps since startup is accounted for.
    """
    global _last_refresh_ts
    now = time.time()
    if not force and min_interval > 0 and (now - _last_refresh_ts) < min_interval:
        return hw
    _last_refresh_ts = now
    try:
        vm = psutil.virtual_memory()
        hw.total_ram_gb = vm.total / (1024 ** 3)
        hw.available_ram_gb = vm.available / (1024 ** 3)
    except Exception:  # noqa: BLE001
        pass
    if hw.gpus:
        # NVIDIA: fresh nvidia-smi free memory.
        fresh_nv = {_normalize_gpu_key(g.name): g for g in _detect_nvidia_smi()}
        for g in hw.gpus:
            if g.vendor == "nvidia":
                f = fresh_nv.get(_normalize_gpu_key(g.name))
                if f is not None and f.free_vram_gb > 0:
                    g.free_vram_gb = min(f.free_vram_gb, g.vram_gb) if g.vram_gb > 0 else f.free_vram_gb
        # AMD: rocm-smi/amd-smi if available, else Windows GPU memory counters.
        if any(g.vendor == "amd" for g in hw.gpus):
            _apply_amd_vram_pairs(hw.gpus, _detect_amd_smi_pairs())
        _apply_windows_counter_free_vram(hw.gpus, refresh=force)
    return hw


def detect_hardware() -> HardwareProfile:
    """Build a full hardware profile including all detected GPUs and their accurate memory."""
    vm = psutil.virtual_memory()

    gpus: list[GPUInfo] = []
    gpus = _merge_gpus(gpus, _detect_nvidia_smi())
    gpus = _merge_gpus(gpus, _detect_gputil())
    gpus = _merge_gpus(gpus, _detect_windows_registry_64bit())
    gpus = _merge_gpus(gpus, _detect_windows_cim())
    gpus = _merge_gpus(gpus, _detect_windows_wmic())
    gpus = _merge_gpus(gpus, _detect_linux_drm())

    # AMD free VRAM: Linux sysfs is already populated above; supplement with
    # rocm-smi/amd-smi and the generic Windows GPU adapter memory counters.
    if any(g.vendor == "amd" for g in gpus):
        _apply_amd_vram_pairs(gpus, _detect_amd_smi_pairs())
    _apply_windows_counter_free_vram(gpus)

    perf_cores, eff_cores = _detect_hybrid_cores()
    profile = HardwareProfile(
        total_ram_gb=vm.total / (1024 ** 3),
        available_ram_gb=vm.available / (1024 ** 3),
        cpu_cores=psutil.cpu_count(logical=False) or 1,
        cpu_threads=psutil.cpu_count(logical=True) or 1,
        gpus=gpus,
        cpu_name=_detect_cpu_name(),
        cpu_features=_detect_cpu_features(),
        cpu_perf_cores=perf_cores,
        cpu_eff_cores=eff_cores,
    )
    logger.info(
        "Hardware: RAM=%.1fGB (%.1fGB available), CPU=%s %dc/%dt%s, GPUs=%s, recommended=%s",
        profile.total_ram_gb,
        profile.available_ram_gb,
        profile.cpu_name or "CPU",
        profile.cpu_cores,
        profile.cpu_threads,
        f" hybrid P/E={perf_cores}/{eff_cores}" if perf_cores and eff_cores else "",
        [
            f"{g.name} ({g.vram_gb:.1f}GB"
            + (f", {g.free_vram_gb:.1f}GB free" if g.free_vram_gb > 0 else "")
            + ")"
            for g in gpus
        ],
        profile.recommended_backend().value,
    )
    return profile

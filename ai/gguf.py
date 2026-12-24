"""
Lightweight GGUF metadata reader.

Parses the GGUF header + key/value metadata block without loading tensors or
requiring llama.cpp. Used to detect model architecture, training context size,
layer count and MoE / vision / embedding characteristics so DevRoom can pick
safe load defaults and show architecture-aware settings.
"""
from __future__ import annotations

import logging
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

GGUF_MAGIC = b"GGUF"

# GGUF value type ids -> struct format / size
_FIXED_TYPES: dict[int, tuple[str, int]] = {
    0: ("<B", 1),   # UINT8
    1: ("<b", 1),   # INT8
    2: ("<H", 2),   # UINT16
    3: ("<h", 2),   # INT16
    4: ("<I", 4),   # UINT32
    5: ("<i", 4),   # INT32
    6: ("<f", 4),   # FLOAT32
    7: ("<?", 1),   # BOOL
    10: ("<Q", 8),  # UINT64
    11: ("<q", 8),  # INT64
    12: ("<d", 8),  # FLOAT64
}
_STRING_TYPE = 8
_ARRAY_TYPE = 9

_MAX_KV_COUNT = 200_000
_MAX_STRING_LEN = 64 * 1024 * 1024
_MAX_ARRAY_COUNT = 200_000_000


class GgufParseError(ValueError):
    """Raised when a file is not a readable GGUF file."""


@dataclass
class GgufInfo:
    path: Path
    architecture: str = "unknown"
    name: str = ""
    context_length: int = 0
    block_count: int = 0
    embedding_length: int = 0
    head_count: int = 0
    head_count_kv: int = 0
    key_length: int = 0
    value_length: int = 0
    sliding_window: int = 0
    rope_freq_base: float = 0.0
    expert_count: int = 0
    expert_used_count: int = 0
    file_type: int = 0
    sampling_temp: float = 0.0
    sampling_top_k: int = 0
    sampling_top_p: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    tensor_count: int = 0
    weights_bytes: int = 0  # real tensor payload size (file size - data section start)

    @property
    def is_moe(self) -> bool:
        return self.expert_count > 0

    @property
    def is_valid(self) -> bool:
        return not self.error and bool(self.architecture)


def _read_exact(f, size: int) -> bytes:
    data = f.read(size)
    if len(data) != size:
        raise GgufParseError("Unexpected end of GGUF file")
    return data


def _read_string(f) -> str:
    length = struct.unpack("<Q", _read_exact(f, 8))[0]
    if length > _MAX_STRING_LEN:
        raise GgufParseError("GGUF string too large")
    return _read_exact(f, length).decode("utf-8", errors="replace")


def _skip_string(f) -> None:
    length = struct.unpack("<Q", _read_exact(f, 8))[0]
    if length > _MAX_STRING_LEN:
        raise GgufParseError("GGUF string too large")
    f.seek(length, 1)


def _skip_array_items(f, elem_type: int, count: int, depth: int = 0) -> None:
    if count > _MAX_ARRAY_COUNT:
        raise GgufParseError("GGUF array too large")
    if elem_type in _FIXED_TYPES:
        f.seek(count * _FIXED_TYPES[elem_type][1], 1)
    else:
        for _ in range(count):
            _skip_value(f, elem_type, depth + 1)


def _skip_value(f, vtype: int, depth: int = 0) -> None:
    if depth > 4:
        raise GgufParseError("GGUF array nesting too deep")
    if vtype in _FIXED_TYPES:
        f.seek(_FIXED_TYPES[vtype][1], 1)
    elif vtype == _STRING_TYPE:
        _skip_string(f)
    elif vtype == _ARRAY_TYPE:
        elem_type = struct.unpack("<I", _read_exact(f, 4))[0]
        count = struct.unpack("<Q", _read_exact(f, 8))[0]
        _skip_array_items(f, elem_type, count, depth)
    else:
        raise GgufParseError(f"Unknown GGUF value type {vtype}")


# Small numeric arrays worth keeping (e.g. per-layer head_count_kv / key_length).
_MAX_KEPT_ARRAY = 8192
# Bool arrays above are skipped as well (sliding_window_pattern etc.) since they
# are not needed for numeric geometry; arrays larger than this are skipped.


def _read_gguf_with_layout(path: Path | str) -> tuple[dict[str, Any], int, int]:
    """Read metadata and compute where the tensor data section starts.

    Returns ``(metadata, tensor_count, data_start)``. ``data_start`` is the
    byte offset of the first tensor payload (aligned), so the real weight size
    is ``file_size - data_start`` without needing a per-type size table.
    """
    p = Path(path)
    metadata: dict[str, Any] = {}
    with p.open("rb") as f:
        magic = _read_exact(f, 4)
        if magic != GGUF_MAGIC:
            raise GgufParseError("Not a GGUF file (bad magic)")
        version = struct.unpack("<I", _read_exact(f, 4))[0]
        if version not in (1, 2, 3):
            raise GgufParseError(f"Unsupported GGUF version {version}")
        tensor_count = struct.unpack("<Q", _read_exact(f, 8))[0]
        kv_count = struct.unpack("<Q", _read_exact(f, 8))[0]
        if kv_count > _MAX_KV_COUNT:
            raise GgufParseError("GGUF metadata count too large")
        if tensor_count > 2_000_000:
            raise GgufParseError("GGUF tensor count too large")

        for _ in range(kv_count):
            key = _read_string(f)
            vtype = struct.unpack("<I", _read_exact(f, 4))[0]
            if vtype in _FIXED_TYPES:
                fmt, size = _FIXED_TYPES[vtype]
                raw = _read_exact(f, size)
                value = struct.unpack(fmt, raw)[0]
                if len(metadata) < 4096:
                    metadata[key] = value
            elif vtype == _STRING_TYPE:
                value = _read_string(f)
                if len(metadata) < 4096:
                    metadata[key] = value
            elif vtype == _ARRAY_TYPE:
                elem_type = struct.unpack("<I", _read_exact(f, 4))[0]
                count = struct.unpack("<Q", _read_exact(f, 8))[0]
                if (
                    elem_type in _FIXED_TYPES
                    and 0 < count <= _MAX_KEPT_ARRAY
                    and elem_type not in (7,)  # skip bool arrays (UNK tokens etc.)
                    and len(metadata) < 4096
                ):
                    fmt, size = _FIXED_TYPES[elem_type]
                    raw = _read_exact(f, count * size)
                    metadata[key] = [
                        struct.unpack_from(fmt, raw, i * size)[0] for i in range(count)
                    ]
                else:
                    _skip_array_items(f, elem_type, count)
            else:
                raise GgufParseError(f"Unknown GGUF value type {vtype} for key {key}")

        # Tensor info entries: name, n_dims, dims[n_dims], ggml_type, offset.
        for _ in range(tensor_count):
            _skip_string(f)
            n_dims = struct.unpack("<I", _read_exact(f, 4))[0]
            if n_dims > 8:
                raise GgufParseError("GGUF tensor has too many dimensions")
            f.seek(8 * n_dims, 1)
            f.seek(4 + 8, 1)
        pos = f.tell()

    raw_align = metadata.get("general.alignment", 32)
    try:
        alignment = int(raw_align)
    except (TypeError, ValueError):
        alignment = 32
    if alignment <= 0 or alignment > (1 << 20):
        alignment = 32
    data_start = ((pos + alignment - 1) // alignment) * alignment
    return metadata, int(tensor_count), data_start


def read_gguf_metadata(path: Path | str) -> dict[str, Any]:
    """Read scalar metadata entries from a GGUF file.

    Scalar values and small numeric arrays (per-layer GQA / head-dimension
    metadata such as ``*.attention.head_count_kv``) are stored; large arrays
    (tokenizer vocabulary, etc.) are skipped without reading their payload.
    """
    metadata, _tensor_count, _data_start = _read_gguf_with_layout(path)
    return metadata


_INFO_CACHE: dict[tuple[str, int, int], GgufInfo] = {}


def _first_int(meta: dict[str, Any], *keys: str, suffix: str = "") -> int:
    for key in keys:
        val = meta.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
        if isinstance(val, (list, tuple)):
            nums = [int(v) for v in val if isinstance(v, (int, float)) and not isinstance(v, bool)]
            if nums:
                return max(nums)
    if suffix:
        for key, val in meta.items():
            if not (key.endswith(suffix) and isinstance(val, (int, float)) and not isinstance(val, bool)):
                continue
            return int(val)
    return 0


def _first_float(meta: dict[str, Any], *keys: str) -> float:
    for key in keys:
        val = meta.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return 0.0


def inspect_gguf(path: Path | str) -> GgufInfo:
    """Read and cache architecture-relevant metadata for a GGUF model file."""
    p = Path(path)
    try:
        st = p.stat()
        cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError as exc:
        return GgufInfo(path=p, error=str(exc))

    cached = _INFO_CACHE.get(cache_key)
    if cached is not None:
        return cached

    info = GgufInfo(path=p)
    try:
        meta, tensor_count, data_start = _read_gguf_with_layout(p)
        info.metadata = meta
        info.tensor_count = int(tensor_count)
        if 0 < data_start < st.st_size:
            info.weights_bytes = int(st.st_size - data_start)
        arch = info.architecture = str(meta.get("general.architecture") or "unknown").strip().lower()
        info.name = str(meta.get("general.name") or p.stem)
        info.context_length = _first_int(meta, f"{arch}.context_length", suffix=".context_length")
        info.block_count = _first_int(meta, f"{arch}.block_count", suffix=".block_count")
        info.embedding_length = _first_int(meta, f"{arch}.embedding_length", suffix=".embedding_length")
        info.head_count = _first_int(meta, f"{arch}.attention.head_count", suffix=".attention.head_count")
        info.head_count_kv = _first_int(meta, f"{arch}.attention.head_count_kv", suffix=".attention.head_count_kv")
        info.key_length = _first_int(
            meta,
            f"{arch}.attention.key_length",
            f"{arch}.attention.key_length_swa",
        )
        info.value_length = _first_int(
            meta,
            f"{arch}.attention.value_length",
            f"{arch}.attention.value_length_swa",
        )
        info.sliding_window = _first_int(
            meta,
            f"{arch}.attention.sliding_window",
            f"{arch}.attention.sliding_window_size",
        )
        info.rope_freq_base = _first_float(meta, f"{arch}.rope.freq_base")
        info.expert_count = _first_int(
            meta,
            f"{arch}.expert_count",
            f"{arch}.moe.expert_count",
            f"{arch}.ffn_expert_count",
            suffix=".expert_count",
        )
        info.expert_used_count = _first_int(
            meta,
            f"{arch}.expert_used_count",
            f"{arch}.moe.expert_used_count",
            suffix=".expert_used_count",
        )
        info.sampling_temp = _first_float(meta, "general.sampling.temp", "general.sampling.temperature")
        info.sampling_top_k = _first_int(meta, "general.sampling.top_k")
        info.sampling_top_p = _first_float(meta, "general.sampling.top_p")
        raw_ft = meta.get("general.file_type")
        if isinstance(raw_ft, (int, float)):
            info.file_type = int(raw_ft)
        if not info.head_count_kv and info.head_count:
            info.head_count_kv = info.head_count
    except Exception as exc:  # noqa: BLE001
        info.error = str(exc)
        logger.debug("Could not parse GGUF metadata for %s: %s", p, exc)

    _INFO_CACHE[cache_key] = info
    return info


_QUANT_RE = re.compile(
    r"(IQ\d(?:_[A-Z0-9]+)?|Q\d(?:_[A-Z0-9]+)?|BF16|F16|F32|MXFP4|TQ\d(?:_[A-Z0-9]+)?)",
    re.IGNORECASE,
)


def guess_quantization(path: Path | str, info: Optional[GgufInfo] = None) -> str:
    """Best-effort quantization label from filename or GGUF file_type."""
    name = Path(path).stem
    m = _QUANT_RE.search(name)
    if m:
        return m.group(1).upper()
    if info is not None and info.file_type:
        # llama.cpp enum: 0 F32, 1 F16, 2 Q4_0, 3 Q4_1, 7 Q8_0, 8 Q5_0, 9 Q5_1,
        # 10 Q2_K, 11 Q3_K_S, 12 Q3_K_M, 13 Q3_K_L, 14 Q4_K_S, 15 Q4_K_M,
        # 16 Q5_K_S, 17 Q5_K_M, 18 Q6_K ...
        labels = {
            0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 4: "Q4_2", 5: "Q4_3",
            6: "Q5_2", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1", 10: "Q2_K",
            11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S",
            15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K",
            19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S", 22: "IQ3_XS",
            23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S",
            27: "IQ3_M", 28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS",
            31: "IQ1_M", 32: "BF16",
        }
        return labels.get(int(info.file_type), "")
    return ""

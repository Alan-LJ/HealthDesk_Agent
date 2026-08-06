"""Polar Verity Sense PMD control and data protocol helpers.

The official Polar SDK only targets Android and iOS.  This module mirrors the
documented PMD wire protocol so the Windows Python collector can communicate
with a Verity Sense without pretending to be an official Python SDK binding.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final


PMD_SERVICE_UUID: Final = "fb005c80-02e7-f387-1cad-8acd2d8df0c8"
PMD_CONTROL_POINT_UUID: Final = "fb005c81-02e7-f387-1cad-8acd2d8df0c8"
PMD_DATA_UUID: Final = "fb005c82-02e7-f387-1cad-8acd2d8df0c8"

MEASUREMENT_PPG: Final = 0x01
MEASUREMENT_ACC: Final = 0x02
MEASUREMENT_PPI: Final = 0x03
MEASUREMENT_SDK_MODE: Final = 0x09

OP_GET_SETTINGS: Final = 0x01
OP_START_MEASUREMENT: Final = 0x02
OP_STOP_MEASUREMENT: Final = 0x03
OP_GET_SDK_MODE_SETTINGS: Final = 0x04
OP_GET_MEASUREMENT_STATUS: Final = 0x05
OP_GET_SDK_MODE_STATUS: Final = 0x06
CONTROL_POINT_RESPONSE: Final = 0xF0

SETTING_SAMPLE_RATE: Final = 0x00
SETTING_RESOLUTION: Final = 0x01
SETTING_RANGE: Final = 0x02
SETTING_RANGE_MILLIUNIT: Final = 0x03
SETTING_CHANNELS: Final = 0x04
SETTING_FACTOR: Final = 0x05
SETTING_SECURITY: Final = 0x06

SETTING_VALUE_WIDTH: Final[dict[int, int]] = {
    SETTING_SAMPLE_RATE: 2,
    SETTING_RESOLUTION: 2,
    SETTING_RANGE: 2,
    SETTING_RANGE_MILLIUNIT: 4,
    SETTING_CHANNELS: 1,
    SETTING_FACTOR: 4,
    SETTING_SECURITY: 16,
}

VERITY_PPG_SAMPLE_RATES: Final = (28, 44, 55, 135, 176)

PMD_ERROR_NAMES: Final[dict[int, str]] = {
    0: "success",
    1: "error_invalid_op_code",
    2: "error_invalid_measurement_type",
    3: "error_not_supported",
    4: "error_invalid_length",
    5: "error_invalid_parameter",
    6: "error_already_in_state",
    7: "error_invalid_resolution",
    8: "error_invalid_sample_rate",
    9: "error_invalid_range",
    10: "error_invalid_mtu",
    11: "error_invalid_number_of_channels",
    12: "error_invalid_state",
    13: "error_device_in_charger",
    14: "error_device_in_offline_mode",
    15: "error_device_in_exercise_mode",
    16: "error_device_in_swimming_mode",
    17: "error_device_in_sdk_mode",
    18: "error_operation_not_permitted",
}


class PmdProtocolError(ValueError):
    """Raised when a PMD command or data frame is malformed or rejected."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class PmdControlPointResponse:
    opcode: int
    measurement_type: int
    status: int
    more: bool
    parameters: bytes

    @property
    def succeeded(self) -> bool:
        return self.status == 0

    def require_success(self, *, allow_already_in_state: bool = False) -> None:
        if self.succeeded or (allow_already_in_state and self.status == 6):
            return
        name = PMD_ERROR_NAMES.get(self.status, f"unknown_status_{self.status}")
        raise PmdProtocolError(f"Polar PMD 命令失败：{name} ({self.status})", status=self.status)


@dataclass(frozen=True, slots=True)
class PmdPpgSample:
    timestamp_ns: int
    channels: tuple[int, int, int]
    ambient: int


@dataclass(frozen=True, slots=True)
class PmdPpgFrame:
    timestamp_ns: int
    frame_type: int
    compressed: bool
    sample_rate_hz: int
    samples: tuple[PmdPpgSample, ...]


@dataclass(frozen=True, slots=True)
class PmdPpiSample:
    timestamp_ns: int
    heart_rate_bpm: int
    pp_interval_ms: int
    error_estimate_ms: int
    blocker_bit: bool
    skin_contact_status: bool
    skin_contact_supported: bool


@dataclass(frozen=True, slots=True)
class PmdPpiFrame:
    timestamp_ns: int
    frame_type: int
    samples: tuple[PmdPpiSample, ...]


def parse_control_point_response(payload: bytes) -> PmdControlPointResponse:
    if len(payload) < 5 or payload[0] != CONTROL_POINT_RESPONSE:
        raise PmdProtocolError("不是有效的 Polar PMD Control Point 响应")
    return PmdControlPointResponse(
        opcode=payload[1],
        measurement_type=payload[2],
        status=payload[3],
        more=bool(payload[4]),
        parameters=payload[5:],
    )


def parse_settings(payload: bytes) -> dict[int, list[int]]:
    """Parse PMD setting blocks into ``setting_type -> supported values``."""

    settings: dict[int, list[int]] = {}
    offset = 0
    while offset < len(payload):
        if offset + 2 > len(payload):
            raise PmdProtocolError("Polar PMD setting block 被截断")
        setting_type, count = payload[offset], payload[offset + 1]
        offset += 2
        width = SETTING_VALUE_WIDTH.get(setting_type)
        if width is None:
            raise PmdProtocolError(f"未知 Polar PMD setting type：{setting_type}")
        required = count * width
        if offset + required > len(payload):
            raise PmdProtocolError("Polar PMD setting value 被截断")
        values = [
            int.from_bytes(payload[position : position + width], "little", signed=False)
            for position in range(offset, offset + required, width)
        ]
        settings.setdefault(setting_type, []).extend(values)
        offset += required
    return settings


def select_stream_settings(
    available: dict[int, list[int]],
    requested_sample_rate_hz: int | None = 55,
) -> dict[int, int]:
    """Select one valid setting per PMD category, preferring Verity's 55 Hz default."""

    selected: dict[int, int] = {}
    for setting_type, values in available.items():
        if not values or setting_type in {SETTING_FACTOR, SETTING_SECURITY}:
            continue
        if setting_type == SETTING_SAMPLE_RATE:
            requested = requested_sample_rate_hz or 55
            selected[setting_type] = min(values, key=lambda value: (abs(value - requested), -value))
        else:
            selected[setting_type] = max(values)
    return selected


def serialize_selected_settings(settings: dict[int, int]) -> bytes:
    output = bytearray()
    for setting_type in sorted(settings):
        if setting_type in {SETTING_FACTOR, SETTING_SECURITY}:
            continue
        width = SETTING_VALUE_WIDTH.get(setting_type)
        if width is None:
            raise PmdProtocolError(f"未知 Polar PMD setting type：{setting_type}")
        output.extend((setting_type, 1))
        output.extend(int(settings[setting_type]).to_bytes(width, "little", signed=False))
    return bytes(output)


def build_query_settings(measurement_type: int, *, sdk_mode: bool = False) -> bytes:
    opcode = OP_GET_SDK_MODE_SETTINGS if sdk_mode else OP_GET_SETTINGS
    return bytes((opcode, measurement_type))


def build_start_measurement(measurement_type: int, settings: dict[int, int] | None = None) -> bytes:
    return bytes((OP_START_MEASUREMENT, measurement_type)) + serialize_selected_settings(settings or {})


def build_stop_measurement(measurement_type: int) -> bytes:
    return bytes((OP_STOP_MEASUREMENT, measurement_type))


def build_start_sdk_mode() -> bytes:
    return build_start_measurement(MEASUREMENT_SDK_MODE)


def build_stop_sdk_mode() -> bytes:
    return build_stop_measurement(MEASUREMENT_SDK_MODE)


def _signed_little_endian(payload: bytes) -> int:
    if not payload:
        raise PmdProtocolError("不能解析空的有符号整数")
    unsigned = int.from_bytes(payload, "little", signed=False)
    sign_bit = 1 << (len(payload) * 8 - 1)
    return unsigned - (1 << (len(payload) * 8)) if unsigned & sign_bit else unsigned


def _sample_timestamps(frame_timestamp_ns: int, count: int, sample_rate_hz: int) -> list[int]:
    if sample_rate_hz <= 0:
        raise PmdProtocolError("PPG 采样率必须大于 0")
    interval_ns = round(1_000_000_000 / sample_rate_hz)
    return [frame_timestamp_ns - (count - 1 - index) * interval_ns for index in range(count)]


def _decode_ppg_raw(content: bytes) -> list[tuple[int, int, int, int]]:
    if not content or len(content) % 12:
        raise PmdProtocolError("Polar PPG raw frame 长度必须是 12 字节的整数倍")
    return [
        tuple(_signed_little_endian(content[offset + index : offset + index + 3]) for index in range(0, 12, 3))
        for offset in range(0, len(content), 12)
    ]


def _decode_signed_bits(bit_stream: int, offset: int, width: int) -> int:
    value = (bit_stream >> offset) & ((1 << width) - 1)
    sign_bit = 1 << (width - 1)
    return value - (1 << width) if value & sign_bit else value


def _decode_ppg_compressed_type_0(content: bytes) -> list[tuple[int, int, int, int]]:
    if len(content) < 12:
        raise PmdProtocolError("Polar PPG compressed frame 缺少 reference sample")
    reference = tuple(_signed_little_endian(content[index : index + 3]) for index in range(0, 12, 3))
    samples: list[tuple[int, int, int, int]] = [reference]
    previous = list(reference)
    offset = 12
    while offset < len(content):
        if offset + 2 > len(content):
            raise PmdProtocolError("Polar PPG delta block 被截断")
        delta_width, sample_count = content[offset], content[offset + 1]
        offset += 2
        if not 1 <= delta_width <= 32:
            raise PmdProtocolError(f"不支持的 Polar PPG delta 位宽：{delta_width}")
        bit_count = sample_count * 4 * delta_width
        byte_count = math.ceil(bit_count / 8)
        if offset + byte_count > len(content):
            raise PmdProtocolError("Polar PPG delta payload 被截断")
        bit_stream = int.from_bytes(content[offset : offset + byte_count], "little", signed=False)
        bit_offset = 0
        for _ in range(sample_count):
            current: list[int] = []
            for channel in range(4):
                delta = _decode_signed_bits(bit_stream, bit_offset, delta_width)
                bit_offset += delta_width
                previous[channel] += delta
                current.append(previous[channel])
            samples.append(tuple(current))
        offset += byte_count
    return samples


def parse_ppg_frame(payload: bytes, sample_rate_hz: int = 55) -> PmdPpgFrame:
    if len(payload) < 10 or payload[0] != MEASUREMENT_PPG:
        raise PmdProtocolError("不是有效的 Polar PPG data frame")
    timestamp_ns = int.from_bytes(payload[1:9], "little", signed=False)
    frame_byte = payload[9]
    compressed, frame_type = bool(frame_byte & 0x80), frame_byte & 0x7F
    if frame_type != 0:
        raise PmdProtocolError(f"当前仅支持 Polar PPG frame type 0，收到 {frame_type}")
    values = (
        _decode_ppg_compressed_type_0(payload[10:])
        if compressed
        else _decode_ppg_raw(payload[10:])
    )
    timestamps = _sample_timestamps(timestamp_ns, len(values), sample_rate_hz)
    samples = tuple(
        PmdPpgSample(timestamp, (value[0], value[1], value[2]), value[3])
        for timestamp, value in zip(timestamps, values)
    )
    return PmdPpgFrame(timestamp_ns, frame_type, compressed, sample_rate_hz, samples)


def parse_ppi_frame(payload: bytes) -> PmdPpiFrame:
    if len(payload) < 10 or payload[0] != MEASUREMENT_PPI:
        raise PmdProtocolError("不是有效的 Polar PPI data frame")
    timestamp_ns = int.from_bytes(payload[1:9], "little", signed=False)
    frame_type = payload[9] & 0x7F
    if payload[9] & 0x80 or frame_type != 0:
        raise PmdProtocolError("当前仅支持未压缩的 Polar PPI frame type 0")
    content = payload[10:]
    if not content or len(content) % 6:
        raise PmdProtocolError("Polar PPI frame 长度必须是 6 字节的整数倍")
    raw: list[tuple[int, int, int, int]] = []
    for offset in range(0, len(content), 6):
        raw.append(
            (
                content[offset],
                int.from_bytes(content[offset + 1 : offset + 3], "little"),
                int.from_bytes(content[offset + 3 : offset + 5], "little"),
                content[offset + 5],
            )
        )
    # PMD timestamps the final sample.  Backfill earlier samples using PP intervals.
    timestamps = [timestamp_ns] * len(raw)
    cursor = timestamp_ns
    for index in range(len(raw) - 1, 0, -1):
        cursor -= raw[index][1] * 1_000_000
        timestamps[index - 1] = cursor
    samples = tuple(
        PmdPpiSample(
            timestamp_ns=sample_timestamp,
            heart_rate_bpm=heart_rate,
            pp_interval_ms=pp_interval,
            error_estimate_ms=error_estimate,
            blocker_bit=bool(flags & 0x01),
            skin_contact_status=bool(flags & 0x02),
            skin_contact_supported=bool(flags & 0x04),
        )
        for sample_timestamp, (heart_rate, pp_interval, error_estimate, flags) in zip(timestamps, raw)
    )
    return PmdPpiFrame(timestamp_ns, frame_type, samples)


def parse_pmd_data(payload: bytes, *, sample_rate_hz: int = 55) -> PmdPpgFrame | PmdPpiFrame:
    if not payload:
        raise PmdProtocolError("Polar PMD data frame 为空")
    if payload[0] == MEASUREMENT_PPG:
        return parse_ppg_frame(payload, sample_rate_hz)
    if payload[0] == MEASUREMENT_PPI:
        return parse_ppi_frame(payload)
    raise PmdProtocolError(f"当前未实现 Polar PMD measurement type：{payload[0]}")

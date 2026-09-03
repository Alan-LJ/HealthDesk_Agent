"""Multi-device BLE discovery/GATT transport for PPG-derived vitals and ESS sensors."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field
from typing import Any

from ..parsers.environmental_sensing_parser import (
    ENVIRONMENTAL_SENSING_SERVICE_UUID,
    HUMIDITY_UUID,
    TEMPERATURE_UUID,
)
from ..parsers.polar_verity_parser import (
    MEASUREMENT_PPG,
    MEASUREMENT_PPI,
    OP_GET_SDK_MODE_SETTINGS,
    OP_GET_SETTINGS,
    PMD_CONTROL_POINT_UUID,
    PMD_DATA_UUID,
    PmdControlPointResponse,
    PmdPpgFrame,
    PmdPpiFrame,
    PmdProtocolError,
    SETTING_SAMPLE_RATE,
    build_query_settings,
    build_start_measurement,
    build_start_sdk_mode,
    build_stop_measurement,
    build_stop_sdk_mode,
    parse_settings,
    select_stream_settings,
)
from ..plugins.builtin_ble import BuiltinBleCapabilities, build_builtin_ble_capabilities
from ..protocols.advertisements import (
    BleAdvertisementFrame,
    DecodedAdvertisementFeature,
    DecoderRegistry,
)
from ..protocols.gatt import GattDecodeContext, GattDecoderRegistry
from ..services.environment_aggregator import EnvironmentAggregator
from ..services.vital_aggregator import VitalAggregator
from ..storage.db import SQLiteStorage
from ..storage.models import (
    PolarH10Sample,
    PolarVerityPpgFrame,
    RawPacket,
    SensorSample,
    utc_now_iso,
)
from .base import BaseTransport


HEART_RATE_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HEART_RATE_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
AUTO_CHARACTERISTICS = {
    HEART_RATE_MEASUREMENT_UUID,
    TEMPERATURE_UUID,
    HUMIDITY_UUID,
    PMD_CONTROL_POINT_UUID,
    PMD_DATA_UUID,
}
BINARY_CHARACTERISTICS = {
    HEART_RATE_MEASUREMENT_UUID,
    TEMPERATURE_UUID,
    HUMIDITY_UUID,
    PMD_CONTROL_POINT_UUID,
    PMD_DATA_UUID,
}
WINDOWS_PLATFORM = os.name == "nt"


def decode_ble_payload_text(characteristic_uuid: str, payload: bytes) -> str | None:
    """Decode genuinely textual GATT values without corrupting binary sensor frames."""

    if characteristic_uuid.lower() in BINARY_CHARACTERISTICS or not payload:
        return None
    try:
        value = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    # Preserve common whitespace but reject control-heavy binary data that happens
    # to be valid UTF-8.
    if any(not character.isprintable() and character not in "\r\n\t" for character in value):
        return None
    return value


def summarize_ppg_frame(frame: PmdPpgFrame) -> dict[str, Any]:
    """Build a compact, non-waveform summary for logs and Agent-safe metadata."""

    channels = [list(values) for values in zip(*(sample.channels for sample in frame.samples))]
    last = list(frame.samples[-1].channels) if frame.samples else []
    ambient = [sample.ambient for sample in frame.samples]
    return {
        "measurement": "ppg",
        "pmd_timestamp_ns": frame.timestamp_ns,
        "sample_rate_hz": frame.sample_rate_hz,
        "sample_count": len(frame.samples),
        "channel_count": 3,
        "frame_type": frame.frame_type,
        "compressed": frame.compressed,
        "last_ppg": last,
        "ppg_ranges": [[min(values), max(values)] for values in channels] if channels else [],
        "ambient_range": [min(ambient), max(ambient)] if ambient else [],
    }


@dataclass(slots=True)
class BleDeviceInfo:
    name: str
    address: str
    rssi: int | None
    service_uuids: list[str]
    registered: bool = False
    available: bool = True
    last_connected_at: str | None = None


@dataclass(slots=True)
class GattCharacteristicInfo:
    service_uuid: str
    uuid: str
    description: str
    properties: list[str]


@dataclass(slots=True)
class _BleConnection:
    client: Any
    name: str | None
    address: str
    session_id: int | None
    characteristics: list[GattCharacteristicInfo] = field(default_factory=list)
    subscriptions: set[str] = field(default_factory=set)
    poll_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    pmd_response_queue: asyncio.Queue[bytes] = field(default_factory=asyncio.Queue)
    pmd_command_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pmd_settings: dict[int, dict[int, int]] = field(default_factory=dict)
    pmd_active_streams: set[int] = field(default_factory=set)
    pmd_sdk_mode: bool = False
    pmd_reset_vitals_on_frame: bool = False


def device_info_from_scan(device: Any, advertisement: Any | None = None) -> BleDeviceInfo:
    """Normalize Bleak scan results, preferring the live advertised name."""

    advertised_name = getattr(advertisement, "local_name", None) if advertisement else None
    rssi = getattr(advertisement, "rssi", None) if advertisement else getattr(device, "rssi", None)
    service_uuids = list(getattr(advertisement, "service_uuids", []) or []) if advertisement else []
    return BleDeviceInfo(
        advertised_name or getattr(device, "name", None) or "未命名设备",
        device.address,
        rssi,
        [str(value).lower() for value in service_uuids],
    )


def classify_heart_rate_source(device_name: str | None) -> tuple[str, str]:
    """Describe the physical signal source without claiming unsupported raw PPG access."""

    name = (device_name or "").lower()
    if "verity" in name or "polar sense" in name:
        return "polar_verity_sense", "optical_ppg"
    if "h10" in name:
        return "polar_h10", "ecg_chest_strap"
    return "ble_heart_rate", "ppg_or_ecg_derived_heart_rate"


def requires_windows_repair(device_name: str | None) -> bool:
    """Return whether a Polar connection should rebuild its Windows bond."""

    normalized = str(device_name or "").casefold()
    return WINDOWS_PLATFORM and ("polar" in normalized or "verity" in normalized)


class BLETransport(BaseTransport):
    """Maintain independent Bleak clients so PPG and environment sensors can run together."""

    def __init__(
        self,
        storage: SQLiteStorage,
        aggregator: VitalAggregator,
        event_bus=None,
        environment_aggregator: EnvironmentAggregator | None = None,
        environment_poll_sec: float = 10.0,
        advertisement_decoders: DecoderRegistry | None = None,
        gatt_decoders: GattDecoderRegistry | None = None,
        capability_profile: str | None = None,
        install_builtin_plugins: bool = True,
    ) -> None:
        super().__init__(event_bus)
        self.storage = storage
        self.aggregator = aggregator
        self.environment_aggregator = environment_aggregator or EnvironmentAggregator()
        self.environment_poll_sec = max(1.0, float(environment_poll_sec))
        self.capability_profile = (
            capability_profile or os.getenv("HDA_CAPABILITY_PROFILE") or "polar-office"
        )
        self._builtin_capabilities: BuiltinBleCapabilities | None = None
        if install_builtin_plugins:
            self._builtin_capabilities = build_builtin_ble_capabilities(
                self.capability_profile,
                advertisement_decoders=advertisement_decoders,
                gatt_decoders=gatt_decoders,
            )
            self.advertisement_decoders = self._builtin_capabilities.advertisement_decoders
            self.gatt_decoders = self._builtin_capabilities.gatt_decoders
            self.auto_characteristics = self._builtin_capabilities.auto_characteristics
        else:
            self.advertisement_decoders = advertisement_decoders or DecoderRegistry()
            self.gatt_decoders = gatt_decoders or GattDecoderRegistry()
            self.auto_characteristics = frozenset(AUTO_CHARACTERISTICS)
        self._advertisement_dedupe: dict[tuple[str, str, str], tuple[str, float]] = {}
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._run_loop, name="collector-ble-loop", daemon=True)
        self._connections: dict[str, _BleConnection] = {}
        self._active_address: str | None = None
        self._connections_lock = threading.RLock()
        self._scan_devices: dict[str, Any] = {}
        self._scan_info: dict[str, BleDeviceInfo] = {}
        self._advertisement_scanner: Any | None = None
        self._loop_thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coroutine: Any) -> Future:
        if not self._loop.is_running():
            raise RuntimeError("BLE event loop is not running")
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop)

    @property
    def connected_devices(self) -> list[dict[str, str | None]]:
        with self._connections_lock:
            return [
                {"address": item.address, "name": item.name}
                for item in self._connections.values()
                if item.client and item.client.is_connected
            ]

    @property
    def known_devices(self) -> list[dict[str, Any]]:
        return self.storage.known_ble_devices()

    def _handle_advertisement_feature(
        self, decoded: DecodedAdvertisementFeature
    ) -> None:
        """Persist normalized broadcast facts and feed existing semantic events."""

        feature = decoded.feature
        stable_payload = dict(feature.payload)
        stable_payload.pop("last_update_time", None)
        fingerprint = json.dumps(stable_payload, sort_keys=True, separators=(",", ":"))
        key = (decoded.decoder_id, feature.sensor_id, feature.sensor_kind)
        now = time.monotonic()
        previous = self._advertisement_dedupe.get(key)
        if previous and previous[0] == fingerprint and now - previous[1] < 30.0:
            return
        self._advertisement_dedupe[key] = (fingerprint, now)

        timestamp = feature.observed_at.isoformat()
        self.storage.insert_sensor_sample(
            SensorSample(
                source_type="ble_advertisement",
                sensor_type=feature.sensor_kind,
                timestamp=timestamp,
                value_json={
                    **feature.payload,
                    "sensor_id": feature.sensor_id,
                    "decoder_id": decoded.decoder_id,
                    "schema_version": feature.schema_version,
                },
                confidence=feature.confidence,
                quality=feature.quality,
            )
        )
        self.events.emit("feature", feature)
        if feature.sensor_kind == "environment":
            reading = self.environment_aggregator.update(
                temperature_c=feature.payload.get("temperature_c"),
                humidity_percent=feature.payload.get("humidity_percent"),
                device_name=feature.payload.get("device_name"),
                device_address=feature.payload.get("device_address"),
                at=feature.observed_at.timestamp(),
            )
            self.events.emit("environment", reading)

    @property
    def advertisement_monitoring(self) -> bool:
        return self._advertisement_scanner is not None

    def scan(
        self,
        timeout: float = 5.0,
        stop_on_known: bool = True,
        *,
        keep_advertisement_monitoring: bool = False,
    ) -> list[BleDeviceInfo]:
        safe_timeout = max(1.0, min(float(timeout), 30.0))
        return self._submit(
            self._scan(safe_timeout, stop_on_known, keep_advertisement_monitoring)
        ).result(timeout=safe_timeout + 5)

    async def _scan(
        self,
        timeout: float,
        stop_on_known: bool,
        keep_advertisement_monitoring: bool,
    ) -> list[BleDeviceInfo]:
        try:
            from bleak import BleakScanner
        except ImportError as exc:
            raise RuntimeError("缺少 bleak，请先安装 requirements.txt") from exc
        await self._stop_advertisement_monitor()
        known_records = self.storage.known_ble_devices()
        known_by_address = {str(item["address"]): item for item in known_records}
        known_names = {str(item.get("name") or "").casefold() for item in known_records if item.get("name")}
        found_known = asyncio.Event()
        seen: dict[str, BleDeviceInfo] = {}

        def detection_callback(device: Any, advertisement: Any) -> None:
            info = device_info_from_scan(device, advertisement)
            frame = BleAdvertisementFrame.from_scan(device, advertisement)
            outcome = self.advertisement_decoders.decode(frame)
            self.events.emit("advertisement", outcome)
            for error in outcome.errors:
                self.log.warning(
                    "BLE advertisement decoder %s failed during %s: %s",
                    error.decoder_id,
                    error.stage,
                    error.message,
                )
            for decoded in outcome.features:
                try:
                    self._handle_advertisement_feature(decoded)
                except Exception:
                    self.log.exception(
                        "Failed to persist advertisement feature from %s",
                        decoded.decoder_id,
                    )
            known = known_by_address.get(info.address)
            matched_name = info.name.casefold() in known_names
            if known or matched_name:
                info.registered = True
                info.last_connected_at = str((known or {}).get("last_connected_at") or "") or None
            seen[info.address] = info
            self._scan_devices[info.address] = device
            self._scan_info[info.address] = info
            if stop_on_known and (known or matched_name):
                found_known.set()

        mode_text = "，发现历史设备后立即停止" if stop_on_known and known_records else ""
        self._status("scanning", f"正在扫描附近 BLE 设备（最多 {timeout:g} 秒{mode_text}）")
        scanner = BleakScanner(detection_callback=detection_callback)
        stopped_early = False
        await scanner.start()
        try:
            if stop_on_known and known_records:
                try:
                    await asyncio.wait_for(found_known.wait(), timeout=timeout)
                    stopped_early = True
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(timeout)
        finally:
            if keep_advertisement_monitoring:
                self._advertisement_scanner = scanner
            else:
                await scanner.stop()

        result = list(seen.values())
        seen_addresses = set(seen)
        for known in known_records:
            if str(known["address"]) in seen_addresses:
                continue
            result.append(
                BleDeviceInfo(
                    name=str(known.get("name") or "历史 BLE 设备"),
                    address=str(known["address"]),
                    rssi=known.get("rssi"),
                    service_uuids=list(known.get("service_uuids") or []),
                    registered=True,
                    available=False,
                    last_connected_at=known.get("last_connected_at"),
                )
            )
        result.sort(
            key=lambda device: (device.available, device.rssi if device.rssi is not None else -999),
            reverse=True,
        )
        self.events.emit("devices", [asdict(device) for device in result])
        live_count = sum(1 for device in result if device.available)
        suffix = "，已命中历史设备并提前结束" if stopped_early else ""
        if keep_advertisement_monitoring:
            suffix += "；广播数据监听已保持"
        self._status("idle", f"扫描完成：发现 {live_count} 个在线设备{suffix}")
        return result

    def stop_advertisement_monitor(self, timeout: float = 10.0) -> None:
        if not self._loop.is_running():
            return
        self._submit(self._stop_advertisement_monitor()).result(timeout=timeout)

    async def _stop_advertisement_monitor(self) -> None:
        scanner = self._advertisement_scanner
        self._advertisement_scanner = None
        if scanner is not None:
            await scanner.stop()

    def connect(
        self,
        address: str,
        device_name: str | None = None,
        timeout: float | None = None,
    ) -> list[GattCharacteristicInfo]:
        wait_timeout = timeout
        if wait_timeout is None:
            wait_timeout = 120.0 if requires_windows_repair(device_name) else 20.0
        return self._submit(self._connect(address, device_name)).result(
            timeout=float(wait_timeout)
        )

    async def _connect(self, address: str, device_name: str | None) -> list[GattCharacteristicInfo]:
        try:
            from bleak import BleakClient, BleakScanner
        except ImportError as exc:
            raise RuntimeError("缺少 bleak，请先安装 requirements.txt") from exc

        existing = self._connections.get(address)
        if existing and existing.client.is_connected:
            self._active_address = address
            self.events.emit("gatt", [asdict(item) for item in existing.characteristics])
            return existing.characteristics
        if existing:
            self._finalize_connection(address, "stale")

        target = self._scan_devices.get(address)
        if target is None:
            self._status("locating", f"正在快速查找历史设备 {device_name or address}（最多 5 秒）")
            target = await BleakScanner.find_device_by_address(address, timeout=5.0)
            if target is None:
                raise RuntimeError(f"5 秒内未发现 {device_name or address}，请确认设备已开机并靠近电脑")
            self._scan_devices[address] = target
        device_name = device_name or getattr(target, "name", None)
        force_windows_repair = requires_windows_repair(device_name)
        if force_windows_repair:
            self._status(
                "unpairing",
                f"正在清除 {device_name or address} 的旧 Windows 配对记录",
            )
            unpair_client = BleakClient(target, timeout=60.0)
            try:
                await unpair_client.unpair()
            except Exception as exc:
                raise RuntimeError(
                    f"无法清除 {device_name or address} 的 Windows 配对记录：{exc}"
                ) from exc

            self._scan_devices.pop(address, None)
            await asyncio.sleep(1.0)
            self._status(
                "locating",
                f"正在重新发现 {device_name or address}，准备请求 Windows 配对",
            )
            target = await BleakScanner.find_device_by_address(address, timeout=15.0)
            if target is None:
                raise RuntimeError(
                    f"解除旧配对后未发现 {device_name or address}，请确认设备仍处于心率模式"
                )
            self._scan_devices[address] = target
            self._status(
                "pairing",
                f"正在请求 Windows 配对 {device_name or address}，请在系统弹窗中确认",
            )
        else:
            self._status("connecting", f"正在连接 {device_name or address}")

        client = BleakClient(
            target,
            disconnected_callback=lambda disconnected, target=address: self._on_disconnected(target, disconnected),
            timeout=60.0 if force_windows_repair else 10.0,
            pair=force_windows_repair,
        )
        await client.connect()
        if not client.is_connected:
            raise RuntimeError(f"{device_name or address} 的 BLE/GATT 连接未建立")
        session_id = self.storage.create_session("ble", {"address": address, "name": device_name})
        connection = _BleConnection(client=client, name=device_name, address=address, session_id=session_id)
        with self._connections_lock:
            self._connections[address] = connection
            self._active_address = address

        for service in client.services:
            for characteristic in service.characteristics:
                connection.characteristics.append(
                    GattCharacteristicInfo(
                        service_uuid=str(service.uuid).lower(),
                        uuid=str(characteristic.uuid).lower(),
                        description=str(characteristic.description or ""),
                        properties=[str(value).lower() for value in characteristic.properties],
                    )
                )
        scan_info = self._scan_info.get(address)
        discovered_services = sorted({item.service_uuid for item in connection.characteristics})
        self.storage.remember_ble_device(
            address,
            device_name,
            discovered_services or (scan_info.service_uuids if scan_info else []),
            scan_info.rssi if scan_info else None,
        )
        self._running.set()
        self.events.emit("gatt", [asdict(item) for item in connection.characteristics])
        self._emit_connections()

        if any(
            item.uuid in {TEMPERATURE_UUID, HUMIDITY_UUID}
            for item in connection.characteristics
        ):
            self.environment_aggregator.begin_point_measurement(
                str(session_id),
                device_name=device_name,
                device_address=address,
            )

        for item in connection.characteristics:
            if (
                not client.is_connected
                or self._connections.get(address) is not connection
            ):
                raise RuntimeError(
                    f"{device_name or address} 在 Windows 配对后的 GATT 初始化阶段断开"
                )
            if item.uuid not in self.auto_characteristics:
                continue
            can_notify = "notify" in item.properties or "indicate" in item.properties
            if can_notify:
                try:
                    await self._subscribe(item.uuid, address)
                except Exception as exc:
                    self.log.warning("Automatic BLE subscription failed for %s: %s", item.uuid, exc)
                    self._status(
                        "subscription_warning",
                        f"{device_name or address} 的 {item.uuid} 自动订阅失败，可在 GATT 列表中手动重试",
                    )
                    if (
                        not client.is_connected
                        or self._connections.get(address) is not connection
                    ):
                        raise RuntimeError(
                            f"{device_name or address} 在订阅 GATT 通知时断开：{exc}"
                        ) from exc
            if item.uuid in {TEMPERATURE_UUID, HUMIDITY_UUID} and "read" in item.properties:
                try:
                    await self._read(item.uuid, address)
                except Exception as exc:
                    self.log.warning("Initial ESS read failed for %s: %s", item.uuid, exc)
                if not can_notify:
                    connection.poll_tasks[item.uuid] = asyncio.create_task(
                        self._poll_characteristic(address, item.uuid)
                    )

        if not client.is_connected or self._connections.get(address) is not connection:
            raise RuntimeError(
                f"{device_name or address} 在 GATT 初始化完成前断开"
            )
        if force_windows_repair:
            heart_rate_characteristic = next(
                (
                    item
                    for item in connection.characteristics
                    if item.uuid == HEART_RATE_MEASUREMENT_UUID
                    and ("notify" in item.properties or "indicate" in item.properties)
                ),
                None,
            )
            if heart_rate_characteristic is None:
                await client.disconnect()
                raise RuntimeError(
                    f"{device_name or address} 配对成功，但未发现可订阅的标准心率特征"
                )
            if HEART_RATE_MEASUREMENT_UUID not in connection.subscriptions:
                await client.disconnect()
                raise RuntimeError(
                    f"{device_name or address} 配对成功，但标准心率通知订阅失败"
                )

        self._status("connected", f"已连接 {device_name or address}；当前共 {len(self.connected_devices)} 个 BLE 设备")
        return connection.characteristics

    def _emit_connections(self) -> None:
        self.events.emit("connections", self.connected_devices)

    def _on_disconnected(self, address: str, _client: Any) -> None:
        self._finalize_connection(address, "disconnected")

    def _finalize_connection(self, address: str, status: str) -> None:
        with self._connections_lock:
            connection = self._connections.pop(address, None)
            if self._active_address == address:
                self._active_address = next(iter(self._connections), None)
        if not connection:
            return
        for task in connection.poll_tasks.values():
            task.cancel()
        if connection.session_id:
            try:
                self.storage.finish_session(connection.session_id, status)
            except Exception:
                logging.getLogger(__name__).exception("Failed to finish BLE session")
        if not self.connected_devices:
            self._running.clear()
        self._emit_connections()
        self._status("disconnected", f"BLE 已断开：{connection.name or address}")

    def _get_connection(self, address: str | None = None) -> _BleConnection:
        target = address or self._active_address
        connection = self._connections.get(target or "")
        if not connection or not connection.client.is_connected:
            raise RuntimeError("BLE 设备尚未连接")
        return connection

    def read(self, characteristic_uuid: str, timeout: float = 10.0, address: str | None = None) -> bytes:
        return self._submit(self._read(characteristic_uuid, address)).result(timeout=timeout)

    async def _read(self, characteristic_uuid: str, address: str | None = None) -> bytes:
        connection = self._get_connection(address)
        payload = bytes(await connection.client.read_gatt_char(characteristic_uuid))
        self._handle_payload(connection.address, characteristic_uuid, payload)
        return payload

    def subscribe(self, characteristic_uuid: str, timeout: float = 10.0, address: str | None = None) -> None:
        self._submit(self._subscribe(characteristic_uuid, address)).result(timeout=timeout)

    async def _subscribe(self, characteristic_uuid: str, address: str | None = None) -> None:
        connection = self._get_connection(address)
        normalized_uuid = characteristic_uuid.lower()
        if normalized_uuid in connection.subscriptions:
            return

        def callback(sender: Any, data: bytearray) -> None:
            uuid = str(getattr(sender, "uuid", normalized_uuid)).lower()
            try:
                self._handle_payload(connection.address, uuid, bytes(data))
            except Exception as exc:
                self._error(f"BLE notify 数据处理失败：{exc}", exc)

        await connection.client.start_notify(characteristic_uuid, callback)
        connection.subscriptions.add(normalized_uuid)
        self._status("subscribed", f"已订阅 {connection.name or connection.address} / {characteristic_uuid}")

    def unsubscribe(self, characteristic_uuid: str, timeout: float = 10.0, address: str | None = None) -> None:
        self._submit(self._unsubscribe(characteristic_uuid, address)).result(timeout=timeout)

    async def _unsubscribe(self, characteristic_uuid: str, address: str | None = None) -> None:
        connection = self._get_connection(address)
        normalized_uuid = characteristic_uuid.lower()
        if normalized_uuid in connection.subscriptions:
            await connection.client.stop_notify(characteristic_uuid)
            connection.subscriptions.discard(normalized_uuid)

    async def _restart_standard_heart_rate_subscription(
        self,
        connection: _BleConnection,
    ) -> bool:
        """Rewrite the Heart Rate CCCD after PMD releases the optical sensor."""

        characteristic = next(
            (
                item
                for item in connection.characteristics
                if item.uuid == HEART_RATE_MEASUREMENT_UUID
                and ("notify" in item.properties or "indicate" in item.properties)
            ),
            None,
        )
        if characteristic is None:
            return False

        if HEART_RATE_MEASUREMENT_UUID in connection.subscriptions:
            try:
                await connection.client.stop_notify(HEART_RATE_MEASUREMENT_UUID)
            finally:
                connection.subscriptions.discard(HEART_RATE_MEASUREMENT_UUID)
        await self._subscribe(HEART_RATE_MEASUREMENT_UUID, connection.address)
        return True

    def start_polar_stream(
        self,
        stream_type: str = "ppg",
        sample_rate_hz: int = 55,
        sdk_mode: bool = False,
        timeout: float = 20.0,
        address: str | None = None,
    ) -> dict[str, Any]:
        """Start a Verity Sense PMD PPG or PPI stream.

        ``sdk_mode`` exposes raw PPG with SDK-mode settings, but Polar disables
        Heart Rate and PPI while that device mode is active.
        """

        return self._submit(
            self._start_polar_stream(stream_type, sample_rate_hz, sdk_mode, address)
        ).result(timeout=timeout)

    def _get_pmd_connection(self, address: str | None = None) -> _BleConnection:
        if address:
            connection = self._get_connection(address)
            if PMD_CONTROL_POINT_UUID not in {item.uuid for item in connection.characteristics}:
                raise RuntimeError("所选设备没有 Polar PMD Control Point")
            return connection
        candidates: list[_BleConnection] = []
        active = self._connections.get(self._active_address or "")
        if active:
            candidates.append(active)
        candidates.extend(item for item in self._connections.values() if item is not active)
        for connection in candidates:
            uuids = {item.uuid for item in connection.characteristics}
            if connection.client.is_connected and {PMD_CONTROL_POINT_UUID, PMD_DATA_UUID} <= uuids:
                return connection
        raise RuntimeError("没有已连接且支持 Polar PMD 的 Verity Sense")

    async def _pmd_command(
        self,
        connection: _BleConnection,
        command: bytes,
        *,
        allow_already_in_state: bool = False,
        timeout: float = 8.0,
    ) -> PmdControlPointResponse:
        expected_opcode = command[0]
        expected_measurement = command[1]
        async with connection.pmd_command_lock:
            while True:
                try:
                    connection.pmd_response_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            await connection.client.write_gatt_char(PMD_CONTROL_POINT_UUID, command, response=True)
            parameters = bytearray()
            deadline = self._loop.time() + timeout
            while True:
                remaining = deadline - self._loop.time()
                if remaining <= 0:
                    raise TimeoutError("等待 Polar PMD Control Point 响应超时")
                payload = await asyncio.wait_for(connection.pmd_response_queue.get(), remaining)
                decoded = self.gatt_decoders.decode(
                    GattDecodeContext(
                        device_address=connection.address,
                        device_name=connection.name,
                        characteristic_uuid=PMD_CONTROL_POINT_UUID,
                        payload=payload,
                    )
                )
                if decoded is None or not isinstance(decoded.native, PmdControlPointResponse):
                    raise RuntimeError("Polar PMD Control Point decoder is not available")
                response = decoded.native
                if response.opcode != expected_opcode or response.measurement_type != expected_measurement:
                    continue
                response.require_success(allow_already_in_state=allow_already_in_state)
                parameters.extend(response.parameters)
                if not response.more:
                    return PmdControlPointResponse(
                        opcode=response.opcode,
                        measurement_type=response.measurement_type,
                        status=response.status,
                        more=False,
                        parameters=bytes(parameters),
                    )

    async def _start_polar_stream(
        self,
        stream_type: str,
        sample_rate_hz: int,
        sdk_mode: bool,
        address: str | None,
    ) -> dict[str, Any]:
        normalized = stream_type.strip().lower()
        measurement_types = {"ppg": MEASUREMENT_PPG, "ppi": MEASUREMENT_PPI}
        if normalized not in measurement_types:
            raise ValueError("Polar stream_type 仅支持 ppg 或 ppi")
        if sdk_mode and normalized != "ppg":
            raise ValueError("Polar SDK Mode 不提供 PPI；请改用原始 PPG 或关闭 SDK Mode")
        connection = self._get_pmd_connection(address)
        await self._subscribe(PMD_CONTROL_POINT_UUID, connection.address)
        await self._subscribe(PMD_DATA_UUID, connection.address)
        measurement_type = measurement_types[normalized]

        if sdk_mode and not connection.pmd_sdk_mode:
            await self._pmd_command(
                connection,
                build_start_sdk_mode(),
                allow_already_in_state=True,
            )
            connection.pmd_sdk_mode = True

        query = build_query_settings(measurement_type, sdk_mode=sdk_mode)
        response = await self._pmd_command(connection, query)
        available = parse_settings(response.parameters) if response.parameters else {}
        selected = select_stream_settings(available, sample_rate_hz)
        await self._pmd_command(connection, build_start_measurement(measurement_type, selected))
        connection.pmd_settings[measurement_type] = selected
        connection.pmd_active_streams.add(measurement_type)
        connection.pmd_reset_vitals_on_frame = sdk_mode
        result = {
            "device_address": connection.address,
            "device_name": connection.name,
            "stream_type": normalized,
            "sdk_mode": connection.pmd_sdk_mode,
            "requested_sample_rate_hz": sample_rate_hz if normalized == "ppg" else None,
            "selected_sample_rate_hz": selected.get(SETTING_SAMPLE_RATE) if normalized == "ppg" else None,
            "available_settings": available,
            "selected_settings": selected,
            "status": "streaming",
        }
        self.events.emit("polar_stream_status", result)
        self._status("polar_streaming", f"Verity Sense {normalized.upper()} 数据流已启动")
        return result

    def stop_polar_stream(
        self,
        stream_type: str | None = None,
        disable_sdk_mode: bool = True,
        timeout: float = 20.0,
        address: str | None = None,
    ) -> dict[str, Any]:
        return self._submit(
            self._stop_polar_stream(stream_type, disable_sdk_mode, address)
        ).result(timeout=timeout)

    async def _stop_polar_stream(
        self,
        stream_type: str | None,
        disable_sdk_mode: bool,
        address: str | None,
    ) -> dict[str, Any]:
        connection = self._get_pmd_connection(address)
        mapping = {"ppg": MEASUREMENT_PPG, "ppi": MEASUREMENT_PPI}
        if stream_type is None:
            targets = list(connection.pmd_active_streams)
        else:
            normalized = stream_type.strip().lower()
            if normalized not in mapping:
                raise ValueError("Polar stream_type 仅支持 ppg 或 ppi")
            targets = [mapping[normalized]]
        stopped_measurements: list[int] = []
        for measurement_type in targets:
            if measurement_type not in connection.pmd_active_streams:
                continue
            await self._pmd_command(
                connection,
                build_stop_measurement(measurement_type),
                allow_already_in_state=True,
            )
            connection.pmd_active_streams.discard(measurement_type)
            connection.pmd_settings.pop(measurement_type, None)
            stopped_measurements.append(measurement_type)
        if disable_sdk_mode and connection.pmd_sdk_mode and not connection.pmd_active_streams:
            await self._pmd_command(
                connection,
                build_stop_sdk_mode(),
                allow_already_in_state=True,
            )
            connection.pmd_sdk_mode = False

        heart_rate_subscription_restarted = False
        if not connection.pmd_active_streams:
            trend = self.aggregator.resume_heart_rate_stream()
            self.events.emit("vital_trend", trend)
            try:
                heart_rate_subscription_restarted = (
                    await self._restart_standard_heart_rate_subscription(connection)
                )
            except Exception as exc:
                self.log.warning(
                    "Standard heart-rate subscription restart failed after PMD stop: %s",
                    exc,
                )
                self._status(
                    "subscription_warning",
                    "PMD 已停止，但标准心率订阅恢复失败；可断开并重新连接 Verity Sense",
                )

        still_streaming = bool(connection.pmd_active_streams)
        result = {
            "device_address": connection.address,
            "stream_type": stream_type or "all",
            "sdk_mode": connection.pmd_sdk_mode,
            "stopped_measurements": stopped_measurements,
            "active_measurements": sorted(connection.pmd_active_streams),
            "heart_rate_subscription_restarted": heart_rate_subscription_restarted,
            "status": "streaming" if still_streaming else "stopped",
        }
        self.events.emit("polar_stream_status", result)
        if still_streaming:
            self._status("polar_streaming", "仍有 Verity Sense PMD 数据流正在运行")
        else:
            self._status("polar_stream_stopped", "Verity Sense PMD 数据流已停止；正在恢复标准心率")
        return result

    async def _poll_characteristic(self, address: str, characteristic_uuid: str) -> None:
        try:
            while True:
                await asyncio.sleep(self.environment_poll_sec)
                connection = self._connections.get(address)
                if not connection or not connection.client.is_connected:
                    return
                try:
                    await self._read(characteristic_uuid, address)
                except Exception as exc:
                    self.log.warning("ESS poll failed for %s: %s", characteristic_uuid, exc)
        except asyncio.CancelledError:
            return

    def _handle_payload(self, address: str, characteristic_uuid: str, payload: bytes) -> None:
        connection = self._connections.get(address)
        device_name = connection.name if connection else None
        session_id = connection.session_id if connection else None
        normalized_uuid = characteristic_uuid.lower()
        parsed: dict[str, Any] | None = None
        parser_name = "raw_bytes"
        pmd_frame: PmdPpgFrame | PmdPpiFrame | None = None
        pmd_response: PmdControlPointResponse | None = None
        selected = connection.pmd_settings.get(MEASUREMENT_PPG, {}) if connection else {}
        decoded = self.gatt_decoders.decode(
            GattDecodeContext(
                device_address=address,
                device_name=device_name,
                characteristic_uuid=normalized_uuid,
                payload=payload,
                sample_rate_hz=selected.get(SETTING_SAMPLE_RATE, 55),
            )
        )
        if decoded is not None:
            parsed = decoded.parsed
            parser_name = decoded.parser_name
            if isinstance(decoded.native, PmdControlPointResponse):
                pmd_response = decoded.native
            elif isinstance(decoded.native, (PmdPpgFrame, PmdPpiFrame)):
                pmd_frame = decoded.native

        timestamp = utc_now_iso()
        packet = RawPacket(
            source_type="ble",
            device_name=device_name,
            device_address=address,
            timestamp=timestamp,
            payload_hex=payload.hex(),
            payload_text=decode_ble_payload_text(normalized_uuid, payload),
            payload_len=len(payload),
            channel=normalized_uuid,
            parser_name=parser_name,
            parsed_json=parsed,
        )
        self.storage.insert_raw_packet(packet, session_id)
        self.events.emit("packet", packet)

        if pmd_response is not None and connection is not None:
            connection.pmd_response_queue.put_nowait(payload)

        if normalized_uuid == HEART_RATE_MEASUREMENT_UUID and parsed:
            sample = PolarH10Sample(
                device_address=address,
                heart_rate_bpm=parsed["heart_rate_bpm"],
                rr_intervals_ms=parsed["rr_intervals_ms"],
                sensor_contact_status=parsed["sensor_contact_status"],
                energy_expended=parsed["energy_expended"],
                raw_payload_hex=payload.hex(),
            )
            # Kept for backwards compatibility with existing local databases and reports.
            self.storage.insert_polar_sample(sample, session_id)
            source, device_type = classify_heart_rate_source(device_name)
            self.storage.insert_sensor_sample(
                SensorSample(
                    source_type="ble",
                    sensor_type="ppg_vital",
                    timestamp=timestamp,
                    value_json={**parsed, "source": source, "device_type": device_type, "device_address": address},
                    confidence=0.95 if parsed["rr_intervals_ms"] else 0.75,
                    quality="high" if parsed["rr_intervals_ms"] else "medium",
                ),
                session_id,
            )
            # Verity Sense reports 0 through the standard Heart Rate service while
            # raw PPG SDK mode is active. Zero is an unavailable value, not a real
            # heart rate, and must not overwrite the active PPG trend.
            if sample.heart_rate_bpm > 0:
                stream_mode = (
                    "ppg"
                    if connection and MEASUREMENT_PPG in connection.pmd_active_streams
                    else "heart_rate"
                )
                trend = self.aggregator.add_sample(
                    sample.heart_rate_bpm,
                    sample.rr_intervals_ms,
                    source=source,
                    device_type=device_type,
                    stream_mode=stream_mode,
                )
            else:
                trend = self.aggregator.trend()
            self.events.emit("heart_rate_sample", sample)
            self.events.emit("polar_sample", sample)
            self.events.emit("vital_trend", trend)
        elif isinstance(pmd_frame, PmdPpgFrame):
            stored_frame = PolarVerityPpgFrame(
                timestamp=timestamp,
                device_address=address,
                pmd_timestamp_ns=pmd_frame.timestamp_ns,
                sample_rate_hz=pmd_frame.sample_rate_hz,
                frame_type=pmd_frame.frame_type,
                compressed=pmd_frame.compressed,
                channels=[list(sample.channels) for sample in pmd_frame.samples],
                ambient=[sample.ambient for sample in pmd_frame.samples],
                raw_payload_hex=payload.hex(),
            )
            self.storage.insert_polar_verity_ppg_frame(stored_frame, session_id)
            self.storage.insert_sensor_sample(
                SensorSample(
                    source_type="ble",
                    sensor_type="ppg_vital",
                    timestamp=timestamp,
                    value_json={
                        "source": "polar_verity_sense",
                        "device_type": "optical_ppg",
                        "device_address": address,
                        "raw_ppg_available": True,
                        "ppg_stream_mode": "ppg",
                        "ppg_sample_rate_hz": pmd_frame.sample_rate_hz,
                        "ppg_channel_count": 3,
                        "sample_count": len(pmd_frame.samples),
                    },
                    confidence=0.9,
                    quality="high",
                ),
                session_id,
            )
            reset_vitals = bool(connection and connection.pmd_reset_vitals_on_frame)
            trend = self.aggregator.update_ppg_stream(
                pmd_frame.sample_rate_hz,
                3,
                reset_vitals=reset_vitals,
            )
            if connection:
                connection.pmd_reset_vitals_on_frame = False
            self.events.emit("ppg_frame", stored_frame)
            self.events.emit("vital_trend", trend)
        elif isinstance(pmd_frame, PmdPpiFrame):
            pp_intervals = [float(sample.pp_interval_ms) for sample in pmd_frame.samples]
            heart_rate = pmd_frame.samples[-1].heart_rate_bpm if pmd_frame.samples else None
            quality = "high" if any(sample.skin_contact_status for sample in pmd_frame.samples) else "medium"
            self.storage.insert_sensor_sample(
                SensorSample(
                    source_type="ble",
                    sensor_type="ppg_vital",
                    timestamp=timestamp,
                    value_json={
                        "source": "polar_verity_sense",
                        "device_type": "optical_ppg",
                        "device_address": address,
                        "heart_rate_bpm": heart_rate,
                        "pp_intervals_ms": pp_intervals,
                        "error_estimates_ms": [sample.error_estimate_ms for sample in pmd_frame.samples],
                        "skin_contact": [sample.skin_contact_status for sample in pmd_frame.samples],
                        "ppg_stream_mode": "ppi",
                    },
                    confidence=0.9 if quality == "high" else 0.7,
                    quality=quality,
                ),
                session_id,
            )
            trend = self.aggregator.add_ppi_samples(heart_rate, pp_intervals)
            self.events.emit("ppi_frame", pmd_frame)
            self.events.emit("vital_trend", trend)
        elif normalized_uuid in {TEMPERATURE_UUID, HUMIDITY_UUID} and parsed:
            self.storage.insert_sensor_sample(
                SensorSample(
                    source_type="ble",
                    sensor_type="environment",
                    timestamp=timestamp,
                    value_json={**parsed, "device_address": address, "device_name": device_name},
                    confidence=0.95,
                    quality="high",
                ),
                session_id,
            )
            reading = self.environment_aggregator.update(
                temperature_c=parsed.get("temperature_c"),
                humidity_percent=parsed.get("humidity_percent"),
                device_name=device_name,
                device_address=address,
                measurement_session_id=str(session_id) if session_id is not None else None,
            )
            self.events.emit("environment", reading)

    def disconnect(self, timeout: float = 10.0, address: str | None = None) -> None:
        self._submit(self._disconnect(address)).result(timeout=timeout)

    async def _disconnect(self, address: str | None = None) -> None:
        connection = self._get_connection(address)
        target = connection.address
        for task in connection.poll_tasks.values():
            task.cancel()
        if connection.client.is_connected:
            await connection.client.disconnect()
        self._finalize_connection(target, "completed")

    def disconnect_all(self, timeout: float = 20.0) -> None:
        self._submit(self._disconnect_all()).result(timeout=timeout)

    async def _disconnect_all(self) -> None:
        for address in list(self._connections):
            try:
                await self._disconnect(address)
            except Exception:
                self.log.exception("BLE disconnect failed for %s", address)

    def stop(self) -> None:
        if self._loop.is_running():
            try:
                self.stop_advertisement_monitor()
            except Exception:
                self.log.exception("BLE advertisement monitor stop failed")
            try:
                self.disconnect_all()
            except Exception:
                self.log.exception("BLE disconnect failed")
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._loop_thread is not threading.current_thread():
                self._loop_thread.join(timeout=3)
        if self._builtin_capabilities is not None:
            self._builtin_capabilities.close()

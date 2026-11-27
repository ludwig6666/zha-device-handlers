"""Aqara Curtain Driver E1 enhanced ZHA quirk (LUMI / lumi.curtain.agl001).

Target: Home Assistant 2026.11.3 (zha 2.4.3, zha-quirks 2.4.1).
Adapted from the bundled DriverE1 and upstream PR zigpy/zha-device-handlers
#5253, with additional verified manufacturer attributes from Zigbee2MQTT's
ZNCLBL01LM converter. No changes to native cover commands or orientation.

PILOT: TEST_IEEE below matches LivingCurtainsIzq1 only. Replace it to select
another motor. Set TEST_IEEE = None only after successful pilot testing to
enable this quirk for all compatible motors.

Calibration: with the curtain parked at an end, clear travel limits, store
that end (closed or open), then move to the other end; the motor stores the
second limit when it reaches its stop. Confirm "Travel limits stored".

Safety: the calibration and hook-control buttons are disabled by default.
Enable calibration only when ready to recalibrate the motor. The native
hooks-lock switch, if exposed, is retained; new registrations default to
disabled, but a previously enabled entity retains its registry setting.
Unlocking may release the motor from its rail. Support the device before
using the unlock button or hooks-lock switch.
"""

from __future__ import annotations

from enum import IntEnum
import logging
from typing import Final

from zigpy import types as t
from zigpy.profiles import zha
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic
from zigpy.zcl.foundation import ZCLAttributeDef
from zigpy.zdo.types import NodeDescriptor

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
    SensorDeviceClass,
    SensorStateClass,
)
from zhaquirks.const import BatterySize
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.xiaomi import (
    LUMI,
    BasicCluster,
    DeviceTemperatureCluster,
    LocalIlluminanceMeasurementCluster,
    XiaomiPowerConfigurationPercent,
)
from zhaquirks.xiaomi.aqara.driver_curtain_e1 import (
    WindowCoveringE1,
    XiaomiAqaraDriverE1,
)

_LOGGER = logging.getLogger(__name__)

TEST_IEEE: str | None = "54:ef:44:10:00:ec:b1:9e"


def _matches_pilot(device) -> bool:
    """Match only the selected motor, or every one after explicit opt-in."""
    if TEST_IEEE is None:
        return True
    return str(device.ieee).lower() == TEST_IEEE.strip().lower()


class CurtainE1ZigpyDevice(CustomZigpyDevice):
    """Retain Xiaomi's legacy wrong-direction-packet compatibility."""

    battery_size = BatterySize.CR2032

    def _find_zcl_cluster(self, hdr: foundation.ZCLHeader, packet: t.ZigbeePacket):
        """Accept Aqara packets with the ZCL direction bit reversed."""
        try:
            return super()._find_zcl_cluster_strict(hdr, packet)
        except KeyError:
            _LOGGER.debug("Curtain E1: retrying inverted ZCL direction")
            return super()._find_zcl_cluster_strict(
                hdr.replace(
                    frame_control=hdr.frame_control.replace(
                        direction=hdr.frame_control.direction.flip()
                    )
                ),
                packet,
            )


class MotorState(IntEnum):
    """Raw motion directions according to the ZNCLBL01LM converter."""

    Closing = 0
    Opening = 1
    Stopped = 2
    Unmapped_3 = 3
    Unknown = 255

    @classmethod
    def _missing_(cls, value):
        return cls.Unknown


class ManualAction(IntEnum):
    """Raw manual operation according to the ZNCLBL01LM converter."""

    Manual_open = 1
    Manual_close = 2
    Unknown = 255

    @classmethod
    def _missing_(cls, value):
        return cls.Unknown


class CurtainE1ManufacturerCluster(XiaomiAqaraDriverE1):
    """Extend the bundled 0xFCC0 cluster without changing existing handling."""

    class AttributeDefs(XiaomiAqaraDriverE1.AttributeDefs):
        """Additional ZNCLBL01LM manufacturer-specific attribute definitions."""

        reported_voltage: Final = ZCLAttributeDef(
            id=0x040B, type=t.uint16_t, is_manufacturer_specific=True
        )
        target_position: Final = ZCLAttributeDef(
            id=0x041F, type=t.uint8_t, is_manufacturer_specific=True
        )
        motor_state: Final = ZCLAttributeDef(
            id=0x0421, type=t.uint8_t, is_manufacturer_specific=True
        )
        manual_action: Final = ZCLAttributeDef(
            id=0x0425, type=t.uint8_t, is_manufacturer_specific=True
        )


CLUSTER = CurtainE1ManufacturerCluster
ATTR = CLUSTER.AttributeDefs


(
    QuirkBuilder(LUMI, "lumi.curtain.agl001")
    .filter(_matches_pilot)
    .zigpy_device_class(CurtainE1ZigpyDevice)
    .node_descriptor(
        NodeDescriptor(0x02, 0x40, 0x80, 0x115F, 0x7F, 0x0064, 0x2C00, 0x0064, 0x00)
    )
    # Same endpoint, cluster IDs and native cover/position code as DriverE1.
    .replaces_endpoint(1, device_type=zha.DeviceType.WINDOW_COVERING_DEVICE)
    .replaces(BasicCluster)
    .replaces(XiaomiPowerConfigurationPercent)
    .replaces(WindowCoveringE1)
    .replaces(CLUSTER)
    .adds(LocalIlluminanceMeasurementCluster)
    .adds(DeviceTemperatureCluster)
    .removes(CLUSTER.cluster_id, cluster_type=ClusterType.Client)
    # Calibration buttons write the exact values verified on physical hardware.
    .write_attr_button(
        ATTR.store_position.name,
        0,
        CLUSTER.cluster_id,
        initially_disabled=True,
        unique_id_suffix="limits_clear",
        translation_key="limits_clear",
        fallback_name="Clear travel limits",
    )
    .write_attr_button(
        ATTR.store_position.name,
        1,
        CLUSTER.cluster_id,
        initially_disabled=True,
        unique_id_suffix="limit_set_closed",
        translation_key="limit_set_closed",
        fallback_name="Store closed limit",
    )
    .write_attr_button(
        ATTR.store_position.name,
        2,
        CLUSTER.cluster_id,
        initially_disabled=True,
        unique_id_suffix="limit_set_open",
        translation_key="limit_set_open",
        fallback_name="Store open limit",
    )
    .binary_sensor(
        ATTR.positions_stored.name,
        CLUSTER.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        attribute_initialized_from_cache=False,
        translation_key="limits_stored",
        fallback_name="Travel limits stored",
    )
    # Despite the attribute name, the raw value is 0=enabled, 1=disabled.
    .switch(
        ATTR.hand_open.name,
        CLUSTER.cluster_id,
        on_value=0,
        off_value=1,
        attribute_initialized_from_cache=False,
        unique_id_suffix="pull_to_start_motor",
        translation_key="pull_to_start_motor",
        fallback_name="Pull to start motor",
    )
    # Preserve the native hooks-lock switch (including its unique ID).
    # Existing registry settings take precedence over this default.
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=CLUSTER.cluster_id,
        unique_id_suffix="hooks_lock",
        new_entity_registry_enabled_default=False,
    )
    # Explicit command buttons also work when the native switch is absent
    # because hooks_lock itself is a write-only manufacturer attribute.
    .write_attr_button(
        ATTR.hooks_lock.name,
        1,
        CLUSTER.cluster_id,
        initially_disabled=True,
        unique_id_suffix="hook_lock_command",
        translation_key="hook_lock_command",
        fallback_name="Lock hooks",
    )
    .write_attr_button(
        ATTR.hooks_lock.name,
        0,
        CLUSTER.cluster_id,
        initially_disabled=True,
        unique_id_suffix="hook_unlock_command",
        translation_key="hook_unlock_command",
        fallback_name="Unlock hooks (support motor first)",
    )
    # Read-only telemetry. Preserve the documented raw manufacturer values,
    # since the native inversion switch may affect the apparent directions.
    # Do not assume they use the ZCL lift percentage convention; check on the
    # pilot. No telemetry modifies the physical motor position.
    # Native hooks-state and power-source sensors are retained, not duplicated.
    .enum(
        ATTR.motor_state.name,
        MotorState,
        CLUSTER.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="motor_state",
        fallback_name="Motor state",
    )
    .binary_sensor(
        ATTR.motor_state.name,
        CLUSTER.cluster_id,
        attribute_converter=lambda value: value in (0, 1),
        device_class=BinarySensorDeviceClass.MOVING,
        entity_type=EntityType.DIAGNOSTIC,
        unique_id_suffix="motor_running",
        translation_key="motor_running",
        fallback_name="Motor running",
    )
    .sensor(
        ATTR.target_position.name,
        CLUSTER.cluster_id,
        attribute_converter=lambda value: value if 0 <= value <= 100 else None,
        suggested_display_precision=0,
        unit="%",
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="target_position",
        fallback_name="Target position (device raw)",
    )
    .enum(
        ATTR.manual_action.name,
        ManualAction,
        CLUSTER.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="manual_action",
        fallback_name="Last manual action",
    )
    .sensor(
        ATTR.reported_voltage.name,
        CLUSTER.cluster_id,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        unit="mV",
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="reported_voltage",
        fallback_name="Motor reported voltage",
    )
    .binary_sensor(
        Basic.AttributeDefs.power_source.name,
        Basic.cluster_id,
        attribute_converter=lambda value: value == 4,
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        entity_type=EntityType.DIAGNOSTIC,
        unique_id_suffix="charging",
        translation_key="curtain_charging",
        fallback_name="Charging",
    )
    .add_to_registry()
)

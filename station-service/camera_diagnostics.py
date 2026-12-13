"""Read-only Windows camera diagnostics. Run with python -m camera_diagnostics."""

from __future__ import annotations

import json
import subprocess

from comtypes import COMError

from camera_config import load_config
from station_cameras import StationCameraManager, discover_station_devices, read_directshow_devices


def usb_ncm_adapters() -> list[dict]:
    script = """
    $ErrorActionPreference = 'Stop'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $adapters = @(Get-NetAdapter | Where-Object InterfaceDescription -Like '*UsbNcm*')
    $profiles = @(Get-NetConnectionProfile)
    $rows = @(foreach ($adapter in $adapters) {
        $categories = @($profiles | Where-Object InterfaceIndex -EQ $adapter.ifIndex |
            ForEach-Object { $_.NetworkCategory.ToString() })
        [pscustomobject]@{
            description = $adapter.InterfaceDescription
            index = $adapter.ifIndex
            status = $adapter.Status
            categories = $categories
            gopro = $adapter.PnPDeviceID -like 'USB\\VID_2672&*'
        }
    })
    ConvertTo-Json -InputObject $rows -Compress
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, encoding="utf-8", errors="replace", check=True, timeout=20,
    )
    return json.loads(result.stdout)


def diagnostic_report(manager: StationCameraManager | None = None) -> tuple[str, bool]:
    lines = ["USB NCM adapters", "----------------"]
    complete = True
    ncm_count = directshow_count = station_count = "unknown"
    try:
        adapters = usb_ncm_adapters()
        gopros = [row for row in adapters if row["gopro"]]
        up = sum(row["status"] == "Up" for row in gopros)
        ncm_count = f"{len(gopros)} GoPro adapters, {up} Up"
        for row in adapters:
            profiles = ", ".join(row["categories"]) or "no active profile"
            lines.append(f'[{row["index"]}] {row["description"]} | {row["status"]} | {profiles}')
    except (OSError, subprocess.SubprocessError, ValueError):
        lines.append("Query failed. Check permission to read Get-NetAdapter and Get-NetConnectionProfile.")
        complete = False

    lines.extend(["", "Windows capture devices", "-----------------------"])
    try:
        devices = read_directshow_devices()
        directshow_count = str(sum("gopro" in device.display_name.casefold() for device in devices))
        for device in devices:
            lines.extend([
                f"[{device.backend_index}] FriendlyName: {device.display_name}",
                f"    DevicePath: {device.device_path or '(absent)'}",
            ])
            if device.moniker_fallback:
                lines.append(f"    Moniker: {device.moniker_fallback}")
            lines.append(f"    Stable ID: {device.id}")
    except (COMError, OSError, RuntimeError, ValueError) as error:
        lines.append(f"DirectShow query failed: {error}")
        complete = False

    lines.extend(["", "Station camera registry", "-----------------------"])
    if manager is None:
        lines.append("CLI snapshot of station discovery and saved roles. Live stream state is available at /cameras/diagnostics.")
        config = load_config()
        states = {}
        try:
            discovered = discover_station_devices()
            station_count = str(sum("gopro" in device.display_name.casefold() and not device.discovery_error for device in discovered))
            states = {device.id: device.discovery_error or "enumerated" for device in discovered}
        except (COMError, OSError, RuntimeError, ValueError) as error:
            lines.append(f"Station enumeration failed: {error}")
            complete = False
    else:
        lines.append("Running station, cached inventory from its last rescan.")
        config = manager.get_camera_config()
        registry = manager.get_cameras()
        station_count = str(sum(
            "gopro" in row["display_name"].casefold() and row["present"]
            for row in registry
        ))
        states = {row["id"]: row["source_error"] or row["availability"] for row in registry}

    for role in ("side", "rear"):
        camera_id = config.get(f"{role}_camera_id")
        if isinstance(camera_id, str):
            states.setdefault(camera_id, "unknown" if station_count == "unknown" else "absent from inventory")
        elif camera_id is not None:
            lines.append(f"Role: {role} | Stable ID: (missing) | State: assignment needs migration")
    for camera_id, state in states.items():
        roles = [role for role in ("side", "rear") if config.get(f"{role}_camera_id") == camera_id]
        lines.append(f"Role: {', '.join(roles) or 'unassigned'} | Stable ID: {camera_id} | State: {state}")
    lines.extend([
        "",
        f"Physical/NCM GoPros: {ncm_count}",
        f"DirectShow GoPro capture devices: {directshow_count}",
        f"Station-discovered GoPros: {station_count}",
    ])
    return "\n".join(lines), complete


if __name__ == "__main__":
    report, complete = diagnostic_report()
    print(report)
    raise SystemExit(0 if complete else 1)

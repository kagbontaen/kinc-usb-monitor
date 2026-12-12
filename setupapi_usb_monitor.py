#!/usr/bin/env python3
"""
setupapi_usb_monitor.py
Fast USB monitor using Windows SetupAPI (no WMI, no libusb).

Copyright (c) 2024-2026 KINC
Author: KINC <kinc7775@gmail.com>
License: MIT
Created: 2024-01-01
Last-Modified: 2026-06-04

This module exposes `SetupAPIUSBMonitor` which watches for USB connect
and disconnect events by querying the Windows SetupAPI device list.

Notes:
- When building a standalone executable with PyInstaller or Nuitka,
  include the `src/icon.ico` resource so notification icons work.
  python -m nuitka --standalone --onefile --windows-icon-from-ico=src/icon.ico --include-data-file=src/icon.ico=src/icon.ico --windows-product-name="KINC USB Monitor" src/setupapi_usb_monitor.py
"""

import ctypes
import time
import os
import sys
import queue
import threading
import re
import subprocess
from contextlib import contextmanager
from datetime import datetime
import shutil

from ctypes import wintypes
try:
    from plyer import notification
    plyer_available = True
except ImportError:
    plyer_available = False

try:
    from tabulate import tabulate
    tabulate_available = True
except ImportError:
    tabulate_available = False

# optional tray support (persistent tray icon)
try:
    from tray_icon import TrayNotifier
    tray_available = True
except Exception:
    TrayNotifier = None
    tray_available = False


def _resource_path(relative_path):
    """Return the path to a resource, handling frozen bundles."""
    if getattr(sys, "frozen", False):
        base_path = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base_path = os.path.dirname(__file__)
    return os.path.join(base_path, relative_path)


icon_path = None
for candidate in ("icon.ico", os.path.join("src", "icon.ico")):
    path = _resource_path(candidate)
    if os.path.exists(path):
        icon_path = path
        break
app = "KINC USB Monitor"


def _shell_execute_as_admin(executable, parameters, parent_hwnd=None):
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    result = shell32.ShellExecuteW(
        parent_hwnd,
        "runas",
        executable,
        parameters,
        None,
        1,
    )
    if not result or int(result) <= 32:
        error = ctypes.get_last_error()
        raise ctypes.WinError(error or int(result or 31))


class SP_CLASSINSTALL_HEADER(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InstallFunction", wintypes.DWORD),
    ]


class SP_PROPCHANGE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("ClassInstallHeader", SP_CLASSINSTALL_HEADER),
        ("StateChange", wintypes.DWORD),
        ("Scope", wintypes.DWORD),
        ("HwProfile", wintypes.DWORD),
    ]


class SetupAPIUSBMonitor:
    """
    Fast USB monitor using Windows SetupAPI (no WMI, no libusb).
    """

    DIGCF_PRESENT = 0x02
    DIGCF_ALLCLASSES = 0x04

    SPDRP_DEVICEDESC = 0x00000000
    SPDRP_HARDWAREID = 0x00000001
    SPDRP_DRIVER = 0x00000009

    INVALID_HANDLE_VALUE = -1
    DIIDFLAG_SHOWSEARCHUI = 0x00000001
    DIF_PROPERTYCHANGE = 0x00000012
    DICS_DISABLE = 0x00000002
    DICS_FLAG_GLOBAL = 0x00000001

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("ClassGuid", ctypes.c_byte * 16),
            ("DevInst", wintypes.DWORD),
            ("Reserved", ctypes.c_void_p),
        ]

    def __init__(self):
        self.stop_event = False

        self.setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

        self.setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
        self.setupapi.SetupDiGetClassDevsW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            wintypes.HWND,
            wintypes.DWORD
        ]

        self.setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
        self.setupapi.SetupDiEnumDeviceInfo.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(self.SP_DEVINFO_DATA)
        ]

        self.setupapi.SetupDiOpenDeviceInfoW.restype = wintypes.BOOL
        self.setupapi.SetupDiOpenDeviceInfoW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCWSTR,
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
        ]

        self.setupapi.SetupDiSetClassInstallParamsW.restype = wintypes.BOOL
        self.setupapi.SetupDiSetClassInstallParamsW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
            ctypes.c_void_p,
            wintypes.DWORD,
        ]

        self.setupapi.SetupDiCallClassInstaller.restype = wintypes.BOOL
        self.setupapi.SetupDiCallClassInstaller.argtypes = [
            wintypes.DWORD,
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
        ]

        self.setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
        self.setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)
        ]

        self.setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
        self.setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)
        ]

        self.setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
        self.setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]

        self.newdev = ctypes.WinDLL("newdev", use_last_error=True)
        self.newdev.DiInstallDevice.restype = wintypes.BOOL
        self.newdev.DiInstallDevice.argtypes = [
            wintypes.HWND,
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.BOOL),
        ]
        self.newdev.DiUninstallDevice.restype = wintypes.BOOL
        self.newdev.DiUninstallDevice.argtypes = [
            wintypes.HWND,
            wintypes.HANDLE,
            ctypes.POINTER(self.SP_DEVINFO_DATA),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.BOOL),
        ]

        # tray notifier will be set when start() is called if available
        self.tray = None
        self.instance_ids = {}

    def _notify(self, title, message, timeout=5):
        """Send a notification either via a running tray notifier or plyer."""
        if getattr(self, "tray", None) is not None:
            try:
                self.tray.notify(title=title, message=message, app_icon=icon_path if icon_path else None, timeout=timeout)
                return
            except Exception:
                pass

        if plyer_available:
            try:
                notification.notify(
                    title=title,
                    message=message,
                    app_icon=icon_path if icon_path else None,
                    app_name=app,
                    timeout=timeout,
                )
            except Exception:
                pass

    def _print_table_header(self):
        # Print a single flowing table header using fixed column widths so
        # subsequent rows can be printed aligned without re-drawing boxes.
        name_w, hwid_w = self._col_sizes()
        time_w = 8
        event_w = 10

        fmt = f"{{:<{time_w}}} {{:<{event_w}}} {{:<{name_w}}} {{:<{hwid_w}}}"
        print(fmt.format("Time", "Event", "Name", "HWID"))
        print("-" * time_w + " " + "-" * event_w + " " + "-" * name_w + " " + "-" * hwid_w)

    def _print_table_row(self, event, name, hwid):
        ts = datetime.now().strftime("%H:%M:%S")
        name_w, hwid_w = self._col_sizes()
        time_w = 8
        event_w = 10

        # truncate columns to fit terminal width and pad to column widths
        name_disp = (name[: name_w - 1] + "…") if len(name) > name_w else name.ljust(name_w)
        hwid_disp = (hwid[: hwid_w - 1] + "…") if len(hwid) > hwid_w else hwid.ljust(hwid_w)

        fmt = f"{{:<{time_w}}} {{:<{event_w}}} {{:<{name_w}}} {{:<{hwid_w}}}"
        print(fmt.format(ts, event, name_disp, hwid_disp))

    def _col_sizes(self):
        try:
            w = shutil.get_terminal_size().columns
        except Exception:
            w = 80
        # Reserve space for time (8 chars like HH:MM:SS) and event (10) plus simple borders (~8 chars for 4 columns)
        reserved = 8 + 10 + 8
        avail = max(20, w - reserved)
        name_w = max(10, int(avail * 0.5))
        hwid_w = max(10, avail - name_w)
        return name_w, hwid_w

    @classmethod
    def _device_group_id(cls, hwid):
        match = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", hwid, re.IGNORECASE)
        if match is None:
            return hwid
        return f"USB\\VID_{match.group(1).upper()}&PID_{match.group(2).upper()}"

    @classmethod
    def _group_devices(cls, devices):
        grouped = {}
        for hwid, name in devices.items():
            group_id = cls._device_group_id(hwid)
            if group_id not in grouped or "&MI_" not in hwid.upper():
                grouped[group_id] = name
        return grouped

    def _get_devices(self):
        devices = {}
        device_instance_ids = {}
        self.instance_ids = {}

        device_info_set = self.setupapi.SetupDiGetClassDevsW(
            None,
            "USB",
            None,
            self.DIGCF_PRESENT | self.DIGCF_ALLCLASSES,
        )

        if device_info_set == self.INVALID_HANDLE_VALUE or device_info_set == 0:
            return devices

        try:
            index = 0

            while True:
                devinfo = self.SP_DEVINFO_DATA()
                devinfo.cbSize = ctypes.sizeof(self.SP_DEVINFO_DATA)

                if not self.setupapi.SetupDiEnumDeviceInfo(device_info_set, index, ctypes.byref(devinfo)):
                    break

                index += 1

                name_buf = ctypes.create_unicode_buffer(512)
                hwid_buf = ctypes.create_unicode_buffer(1024)
                instance_id_buf = ctypes.create_unicode_buffer(1024)
                required = wintypes.DWORD()

                self.setupapi.SetupDiGetDeviceRegistryPropertyW(
                    device_info_set,
                    ctypes.byref(devinfo),
                    self.SPDRP_DEVICEDESC,
                    None,
                    ctypes.cast(name_buf, ctypes.c_void_p),
                    ctypes.sizeof(name_buf),
                    ctypes.byref(required),
                )

                self.setupapi.SetupDiGetDeviceRegistryPropertyW(
                    device_info_set,
                    ctypes.byref(devinfo),
                    self.SPDRP_HARDWAREID,
                    None,
                    ctypes.cast(hwid_buf, ctypes.c_void_p),
                    ctypes.sizeof(hwid_buf),
                    ctypes.byref(required),
                )

                self.setupapi.SetupDiGetDeviceInstanceIdW(
                    device_info_set,
                    ctypes.byref(devinfo),
                    instance_id_buf,
                    len(instance_id_buf),
                    ctypes.byref(required),
                )

                name = name_buf.value
                hwid = hwid_buf.value

                if hwid:
                    devices[hwid] = name
                    device_instance_ids[hwid] = instance_id_buf.value
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(device_info_set)

        self.instance_ids = device_instance_ids
        return devices

    @contextmanager
    def _open_device_info(self, instance_id, parent_hwnd=None):
        device_info_set = self.setupapi.SetupDiGetClassDevsW(
            None,
            None,
            None,
            self.DIGCF_ALLCLASSES,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if not device_info_set or device_info_set in (-1, invalid_handle):
            raise ctypes.WinError(ctypes.get_last_error())

        device_info = self.SP_DEVINFO_DATA()
        device_info.cbSize = ctypes.sizeof(self.SP_DEVINFO_DATA)
        if not self.setupapi.SetupDiOpenDeviceInfoW(
            device_info_set,
            instance_id,
            parent_hwnd,
            0,
            ctypes.byref(device_info),
        ):
            error = ctypes.get_last_error()
            self.setupapi.SetupDiDestroyDeviceInfoList(device_info_set)
            raise ctypes.WinError(error)

        try:
            yield device_info_set, device_info
        finally:
            self.setupapi.SetupDiDestroyDeviceInfoList(device_info_set)

    def update_device_driver(self, instance_id, parent_hwnd):
        with self._open_device_info(instance_id, parent_hwnd) as (device_set, device_info):
            need_reboot = wintypes.BOOL()
            if not self.newdev.DiInstallDevice(
                parent_hwnd,
                device_set,
                ctypes.byref(device_info),
                None,
                self.DIIDFLAG_SHOWSEARCHUI,
                ctypes.byref(need_reboot),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return bool(need_reboot.value)

    def disable_device(self, instance_id, parent_hwnd):
        with self._open_device_info(instance_id, parent_hwnd) as (device_set, device_info):
            params = SP_PROPCHANGE_PARAMS()
            params.ClassInstallHeader.cbSize = ctypes.sizeof(SP_CLASSINSTALL_HEADER)
            params.ClassInstallHeader.InstallFunction = self.DIF_PROPERTYCHANGE
            params.StateChange = self.DICS_DISABLE
            params.Scope = self.DICS_FLAG_GLOBAL
            params.HwProfile = 0
            if not self.setupapi.SetupDiSetClassInstallParamsW(
                device_set,
                ctypes.byref(device_info),
                ctypes.byref(params),
                ctypes.sizeof(params),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not self.setupapi.SetupDiCallClassInstaller(
                self.DIF_PROPERTYCHANGE,
                device_set,
                ctypes.byref(device_info),
            ):
                raise ctypes.WinError(ctypes.get_last_error())

    def get_driver_inf_path(self, instance_id, parent_hwnd):
        with self._open_device_info(instance_id, parent_hwnd) as (device_set, device_info):
            driver_key = ctypes.create_unicode_buffer(512)
            property_type = wintypes.DWORD()
            required = wintypes.DWORD()
            if not self.setupapi.SetupDiGetDeviceRegistryPropertyW(
                device_set,
                ctypes.byref(device_info),
                self.SPDRP_DRIVER,
                ctypes.byref(property_type),
                ctypes.cast(driver_key, ctypes.c_void_p),
                ctypes.sizeof(driver_key),
                ctypes.byref(required),
            ):
                error = ctypes.get_last_error()
                if error == 13:
                    return None
                raise ctypes.WinError(error)

        import winreg

        registry_path = "SYSTEM\\CurrentControlSet\\Control\\Class\\" + driver_key.value
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, registry_path) as key:
                inf_path = winreg.QueryValueEx(key, "InfPath")[0]
        except FileNotFoundError:
            return None

        if not re.fullmatch(r"oem\d+\.inf", inf_path, re.IGNORECASE):
            return None
        return inf_path

    def uninstall_device(self, instance_id, parent_hwnd):
        with self._open_device_info(instance_id, parent_hwnd) as (device_set, device_info):
            need_reboot = wintypes.BOOL()
            if not self.newdev.DiUninstallDevice(
                parent_hwnd,
                device_set,
                ctypes.byref(device_info),
                0,
                ctypes.byref(need_reboot),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return bool(need_reboot.value)

    @staticmethod
    def delete_driver_package(inf_path):
        result = subprocess.run(
            ["pnputil.exe", "/delete-driver", inf_path, "/uninstall"],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            message = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(message or f"pnputil exited with code {result.returncode}")

    @staticmethod
    def open_device_properties(instance_id, parent_hwnd=None):
        executable = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "DeviceProperties.exe",
        )
        return _shell_execute_as_admin(
            executable,
            subprocess.list2cmdline([instance_id]),
            parent_hwnd,
        )

    @staticmethod
    def launch_elevated_action(action, instance_id, device_name, parent_hwnd=None):
        arguments = []
        if not getattr(sys, "frozen", False):
            arguments.append(os.path.abspath(__file__))
        arguments.extend(
            ["--admin-action", action, instance_id, device_name]
        )
        return _shell_execute_as_admin(
            sys.executable,
            subprocess.list2cmdline(arguments),
            parent_hwnd,
        )

    def start(self, on_connect=None, on_disconnect=None, interval=0.1, table=False,
              console=True, on_initial=None):
        if console:
            print("[*] SetupAPI USB monitor started")
        
        # start tray icon if available so user gets a persistent icon
        if tray_available and TrayNotifier is not None:
            try:
                if console:
                    print("[*] Starting tray icon")
                self.tray = TrayNotifier(icon_path=icon_path, app_name=app, on_quit=self.stop)
                self.tray.start()
            except Exception:
                if console:
                    print("[!] Tray icon failed to start")
                self.tray = None

        # send startup notification
        self._notify(title="USB Monitor Started", message="Monitoring USB devices connected...", timeout=5)
        
        if table:
            self._print_table_header()
        
        prev = self._get_devices()
        prev_notification_groups = self._group_devices(prev)
        if on_initial:
            on_initial(prev)
        if console and len(prev) > 0:
            if table:
                self._print_table_row("INITIAL", f"{len(prev)} devices", "")
            else:
                print(f"[*] Initial devices: {len(prev)}")

            for hwid, name in prev.items():
                if table:
                    self._print_table_row("CONNECTED", name, hwid)
                else:
                    print(f"[+] CONNECTED {name} | {hwid}")

        while not self.stop_event:
            time.sleep(interval)

            curr = self._get_devices()
            curr_notification_groups = self._group_devices(curr)

            # CONNECTED
            for hwid, name in curr.items():
                if hwid not in prev:
                    if console:
                        if table:
                            self._print_table_row("CONNECTED", name, hwid)
                        else:
                            print(f"[+] CONNECTED: {name} | {hwid}")
                    if on_connect:
                        on_connect(hwid, name)

            # DISCONNECTED
            for hwid, name in prev.items():
                if hwid not in curr:
                    if console:
                        if table:
                            self._print_table_row("DISCONNECT", name, hwid)
                        else:
                            print(f"[-] DISCONNECTED: {name} | {hwid}")
                    if on_disconnect:
                        on_disconnect(hwid, name)

            for group_id, name in curr_notification_groups.items():
                if group_id not in prev_notification_groups:
                    self._notify(
                        title="USB Device Connected",
                        message=f"{name}\n{group_id}",
                        timeout=5,
                    )

            for group_id, name in prev_notification_groups.items():
                if group_id not in curr_notification_groups:
                    self._notify(
                        title="USB Device Disconnected",
                        message=f"{name}\n{group_id}",
                        timeout=5,
                    )

            prev = curr
            prev_notification_groups = curr_notification_groups

    def stop(self):
        self.stop_event = True


def run_gui():
    """Run the USB monitor with a simple desktop interface."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title(app)
    root.geometry("900x560")
    root.minsize(600, 360)

    try:
        monitor = SetupAPIUSBMonitor()
    except Exception as exc:
        messagebox.showerror(app, f"Could not initialize the USB monitor:\n{exc}", parent=root)
        root.destroy()
        return

    container = ttk.Frame(root, padding=12)
    container.pack(fill="both", expand=True)

    ttk.Label(container, text="Connected USB devices", font=("", 12, "bold")).pack(anchor="w")
    devices_frame = ttk.Frame(container)
    devices_frame.pack(fill="both", expand=True, pady=(6, 12))
    devices = ttk.Treeview(
        devices_frame,
        columns=("name", "hwid"),
        show="headings",
        height=12,
    )
    devices.heading("name", text="Device")
    devices.heading("hwid", text="Hardware ID")
    devices.column("name", width=260, minwidth=120, stretch=True, anchor="w")
    devices.column("hwid", width=560, minwidth=180, stretch=True, anchor="w")
    devices.grid(row=0, column=0, sticky="nsew")
    devices_y_scrollbar = ttk.Scrollbar(
        devices_frame, orient="vertical", command=devices.yview
    )
    devices_y_scrollbar.grid(row=0, column=1, sticky="ns")
    devices_x_scrollbar = ttk.Scrollbar(
        devices_frame, orient="horizontal", command=devices.xview
    )
    devices_x_scrollbar.grid(row=1, column=0, sticky="ew")
    devices.configure(
        xscrollcommand=devices_x_scrollbar.set,
        yscrollcommand=devices_y_scrollbar.set,
    )
    devices_frame.columnconfigure(0, weight=1)
    devices_frame.rowconfigure(0, weight=1)

    status = tk.StringVar(value="Starting monitor...")
    ttk.Label(container, textvariable=status).pack(anchor="w")
    ttk.Label(container, text="Recent activity", font=("", 10, "bold")).pack(anchor="w", pady=(10, 4))
    activity_frame = ttk.Frame(container)
    activity_frame.pack(fill="both", expand=False)
    activity = ttk.Treeview(
        activity_frame,
        columns=("time", "event", "device", "hwid", "instance_id"),
        show="headings",
        height=7,
    )
    for column, heading in (
        ("time", "Time"),
        ("event", "Event"),
        ("device", "Device"),
        ("hwid", "Hardware ID"),
        ("instance_id", "Instance ID"),
    ):
        activity.heading(column, text=heading)
    activity.column("time", width=90, minwidth=70, stretch=False, anchor="w")
    activity.column("event", width=110, minwidth=90, stretch=False, anchor="w")
    activity.column("device", width=220, minwidth=120, stretch=True, anchor="w")
    activity.column("hwid", width=360, minwidth=180, stretch=True, anchor="w")
    activity.column("instance_id", width=480, minwidth=180, stretch=True, anchor="w")
    activity.grid(row=0, column=0, sticky="nsew")
    activity_y_scrollbar = ttk.Scrollbar(
        activity_frame, orient="vertical", command=activity.yview
    )
    activity_y_scrollbar.grid(row=0, column=1, sticky="ns")
    activity_x_scrollbar = ttk.Scrollbar(
        activity_frame, orient="horizontal", command=activity.xview
    )
    activity_x_scrollbar.grid(row=1, column=0, sticky="ew")
    activity.configure(
        xscrollcommand=activity_x_scrollbar.set,
        yscrollcommand=activity_y_scrollbar.set,
    )
    activity_frame.columnconfigure(0, weight=1)
    activity_frame.rowconfigure(0, weight=1)

    events = queue.Queue()
    known_instance_ids = {}

    def record_initial(found_devices):
        current_instance_ids = dict(monitor.instance_ids)
        known_instance_ids.update(current_instance_ids)
        events.put(("initial", found_devices, current_instance_ids))

    def record_event(event, hwid, name):
        if event == "connected":
            instance_id = monitor.instance_ids.get(hwid, "")
            known_instance_ids[hwid] = instance_id
        else:
            instance_id = known_instance_ids.pop(hwid, monitor.instance_ids.get(hwid, ""))
        events.put((event, hwid, name, instance_id))

    def monitor_devices():
        try:
            monitor.start(
                on_connect=lambda hwid, name: record_event("connected", hwid, name),
                on_disconnect=lambda hwid, name: record_event("disconnected", hwid, name),
                console=False,
                on_initial=record_initial,
            )
        except Exception as exc:
            events.put(("error", str(exc)))
        finally:
            events.put(("stopped",))

    def add_activity(event, device, hwid="", instance_id=""):
        if event in ("Connected", "Disconnected"):
            hwid = hwid or "Unavailable"
            instance_id = instance_id or "Unavailable"
        activity.insert(
            "",
            0,
            values=(
                datetime.now().strftime("%H:%M:%S"),
                event,
                device,
                hwid,
                instance_id,
            ),
        )
        entries = activity.get_children()
        if len(entries) > 100:
            activity.delete(entries[-1])

    def process_events():
        while True:
            try:
                event = events.get_nowait()
            except queue.Empty:
                break

            if event[0] == "initial":
                for hwid, name in event[1].items():
                    devices.insert("", tk.END, iid=hwid, values=(name, hwid))
                add_activity("Started", f"{len(event[1])} device(s) connected", "")
                for hwid, name in event[1].items():
                    add_activity("Connected", name, hwid, event[2].get(hwid, ""))
                status.set("Monitoring")
            elif event[0] in ("connected", "disconnected"):
                kind, hwid, name, instance_id = event
                if kind == "connected":
                    if not devices.exists(hwid):
                        devices.insert("", tk.END, iid=hwid, values=(name, hwid))
                    add_activity("Connected", name, hwid, instance_id)
                else:
                    if devices.exists(hwid):
                        devices.delete(hwid)
                    add_activity("Disconnected", name, hwid, instance_id)
            elif event[0] == "error":
                status.set("Monitor error")
                messagebox.showerror(app, f"USB monitoring failed:\n{event[1]}", parent=root)
            elif event[0] == "stopped":
                if status.get() == "Monitoring":
                    status.set("Stopped")

        if root.winfo_exists():
            root.after(100, process_events)

    def close_window():
        monitor.stop()
        root.destroy()

    def selected_device():
        selection = devices.selection()
        if not selection:
            messagebox.showinfo(app, "Select a device first.", parent=root)
            return None

        hwid = selection[0]
        name = devices.item(hwid, "values")[0]
        instance_id = monitor.instance_ids.get(hwid)
        if not instance_id:
            messagebox.showerror(
                app,
                "The selected device's instance ID is unavailable.",
                parent=root,
            )
            return None
        return name, hwid, instance_id

    def show_device_properties():
        selected = selected_device()
        if selected is None:
            return
        _, _, instance_id = selected
        try:
            monitor.open_device_properties(instance_id, root.winfo_id())
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1223:
                return
            messagebox.showerror(
                app,
                f"Could not open device properties:\n{exc}",
                parent=root,
            )

    def launch_elevated_device_action(action):
        selected = selected_device()
        if selected is None:
            return
        name, _, instance_id = selected
        try:
            monitor.launch_elevated_action(
                action,
                instance_id,
                name,
                root.winfo_id(),
            )
        except Exception as exc:
            if getattr(exc, "winerror", None) == 1223:
                return
            messagebox.showerror(
                app,
                f"Could not start the elevated {action} action for {name}:\n{exc}",
                parent=root,
            )

    def update_selected_driver():
        launch_elevated_device_action("update")

    def uninstall_selected_driver():
        launch_elevated_device_action("uninstall")

    def disable_selected_device():
        launch_elevated_device_action("disable")

    device_menu = tk.Menu(root, tearoff=0)
    device_menu.add_command(label="Update drivers...", command=update_selected_driver)
    device_menu.add_command(label="Uninstall drivers...", command=uninstall_selected_driver)
    device_menu.add_command(label="Properties...", command=show_device_properties)
    device_menu.add_separator()
    device_menu.add_command(label="Disable device...", command=disable_selected_device)

    def show_device_menu(event):
        row = devices.identify_row(event.y)
        if not row:
            return
        devices.selection_set(row)
        devices.focus(row)
        try:
            device_menu.tk_popup(event.x_root, event.y_root)
        finally:
            device_menu.grab_release()

    devices.bind("<Button-3>", show_device_menu)
    devices.bind("<Double-1>", lambda event: show_device_properties())
    root.protocol("WM_DELETE_WINDOW", close_window)
    threading.Thread(target=monitor_devices, daemon=True).start()
    root.after(100, process_events)
    root.mainloop()


def run_admin_action(action, instance_id, device_name):
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    try:
        monitor = SetupAPIUSBMonitor()
        parent_hwnd = root.winfo_id()

        if action == "update":
            needs_reboot = monitor.update_device_driver(instance_id, parent_hwnd)
            message = (
                f"Windows installed the best matching driver available locally "
                f"for {device_name}."
            )
            if needs_reboot:
                message += "\nRestart Windows to complete the update."
            messagebox.showinfo("Driver update", message, parent=root)
            return

        if action == "disable":
            if not messagebox.askyesno(
                "Disable device",
                f"Disable {device_name}? It may stop working immediately.",
                parent=root,
            ):
                return
            monitor.disable_device(instance_id, parent_hwnd)
            messagebox.showinfo(
                "Disable device",
                f"{device_name} was disabled.",
                parent=root,
            )
            return

        if action == "uninstall":
            if not messagebox.askyesno(
                "Uninstall device",
                f"Uninstall {device_name} and its child devices from this computer?",
                parent=root,
            ):
                return

            inf_path = monitor.get_driver_inf_path(instance_id, parent_hwnd)
            remove_package = False
            if inf_path:
                remove_package = messagebox.askyesno(
                    "Also delete driver package?",
                    f"Delete {inf_path} from the driver store too? "
                    "Other devices may use this package.",
                    parent=root,
                )
            else:
                messagebox.showwarning(
                    "Driver package unavailable",
                    "Windows did not report a removable OEM driver package. "
                    "Only the device will be uninstalled.",
                    parent=root,
                )

            needs_reboot = monitor.uninstall_device(instance_id, parent_hwnd)
            if remove_package:
                try:
                    monitor.delete_driver_package(inf_path)
                except Exception as exc:
                    messagebox.showerror(
                        app,
                        f"The device was uninstalled, but {inf_path} could not "
                        f"be deleted:\n{exc}",
                        parent=root,
                    )
                    return
            message = f"{device_name} was uninstalled."
            if needs_reboot:
                message += "\nRestart Windows to complete the removal."
            messagebox.showinfo("Uninstall device", message, parent=root)
            return

        raise ValueError(f"Unknown elevated device action: {action}")
    except Exception as exc:
        messagebox.showerror(
            app,
            f"The elevated {action} action failed for {device_name}:\n{exc}",
            parent=root,
        )
    finally:
        root.destroy()


def main(argv=None):
    """Launch the GUI unless terminal mode is explicitly requested."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] == "--admin-action":
        if len(arguments) != 4:
            raise SystemExit("Invalid elevated device-action arguments")
        run_admin_action(arguments[1], arguments[2], arguments[3])
        return
    if any(argument in ("-c", "-C") for argument in arguments):
        monitor = SetupAPIUSBMonitor()
        try:
            monitor.start(table=tabulate_available)
        except KeyboardInterrupt:
            monitor.stop()
            print("\n[✓] Stopped")
            monitor._notify(
                title="USB Monitor Stopped",
                message="Stopped monitoring USB devices.",
                timeout=5,
            )
    else:
        run_gui()


# =========================
# Example usage
# =========================
if __name__ == "__main__":
    main()

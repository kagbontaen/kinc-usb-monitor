import os

import pytest

import setupapi_usb_monitor as usb_monitor
from setupapi_usb_monitor import SetupAPIUSBMonitor


def test_usb_devices_are_grouped_by_vid_and_pid_only():
    group_id = "USB\\VID_8087&PID_0A2B"
    devices = {
        group_id + "&REV_0001&MI_00": "Bluetooth interface",
        "USB\\VID_8087&PID_0A2B&MI_01": "Bluetooth interface 2",
        group_id + "&REV_0002": "Bluetooth Radio",
        "USB\\VID_1234&PID_5678&REV_0001": "Unrelated device",
    }

    assert SetupAPIUSBMonitor._group_devices(devices) == {
        group_id: "Bluetooth Radio",
        "USB\\VID_1234&PID_5678": "Unrelated device",
    }


@pytest.mark.parametrize(
    ("initial", "current", "event_type", "notification_title"),
    [
        (
            {},
            {
                "USB\\VID_8087&PID_0A2B&REV_0001&MI_00": "Interface 0",
                "USB\\VID_8087&PID_0A2B&REV_0001&MI_01": "Interface 1",
            },
            "connected",
            "USB Device Connected",
        ),
        (
            {
                "USB\\VID_8087&PID_0A2B&REV_0001&MI_00": "Interface 0",
                "USB\\VID_8087&PID_0A2B&REV_0001&MI_01": "Interface 1",
            },
            {},
            "disconnected",
            "USB Device Disconnected",
        ),
    ],
)
def test_grouping_only_deduplicates_notifications(
    monkeypatch, initial, current, event_type, notification_title
):
    monitor = object.__new__(SetupAPIUSBMonitor)
    monitor.stop_event = False
    monitor.tray = None
    monitor.instance_ids = {}
    snapshots = iter((initial, current))
    monitor._get_devices = lambda: next(snapshots)
    notifications = []
    monitor._notify = lambda **kwargs: notifications.append(kwargs)
    monkeypatch.setattr(usb_monitor, "tray_available", False)
    monkeypatch.setattr(
        usb_monitor.time,
        "sleep",
        lambda interval: setattr(monitor, "stop_event", True),
    )
    initial_devices = []
    observed_events = []

    monitor.start(
        console=False,
        on_initial=initial_devices.append,
        on_connect=lambda hwid, name: observed_events.append(("connected", hwid, name)),
        on_disconnect=lambda hwid, name: observed_events.append(
            ("disconnected", hwid, name)
        ),
    )

    assert initial_devices == [initial]
    assert len(observed_events) == len(set(initial) ^ set(current))
    assert {event[1] for event in observed_events} == set(initial) ^ set(current)
    matching_notifications = [
        item for item in notifications if item["title"] == notification_title
    ]
    assert len(matching_notifications) == 1


def test_driver_package_removal_uses_pnputil(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(arguments, **kwargs):
        calls.append((arguments, kwargs))
        return Result()

    monkeypatch.setattr(usb_monitor.subprocess, "run", fake_run)

    SetupAPIUSBMonitor.delete_driver_package("oem42.inf")

    assert calls == [
        (
            ["pnputil.exe", "/delete-driver", "oem42.inf", "/uninstall"],
            {"capture_output": True, "text": True},
        )
    ]


def test_properties_opens_windows_dialog_for_selected_instance(monkeypatch):
    calls = []

    def fake_shell_execute(executable, parameters, parent_hwnd):
        calls.append((executable, parameters, parent_hwnd))

    monkeypatch.setattr(usb_monitor, "_shell_execute_as_admin", fake_shell_execute)
    instance_id = "USB\\VID_7825&PID_A2A4\\DEVICE"

    SetupAPIUSBMonitor.open_device_properties(instance_id, 123)

    assert calls == [
        (
            os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"),
                "System32",
                "DeviceProperties.exe",
            ),
            usb_monitor.subprocess.list2cmdline([instance_id]),
            123,
        )
    ]


def test_elevated_action_launch_quotes_selected_device(monkeypatch):
    calls = []

    def fake_shell_execute(executable, parameters, parent_hwnd):
        calls.append((executable, parameters, parent_hwnd))

    monkeypatch.setattr(usb_monitor, "_shell_execute_as_admin", fake_shell_execute)
    monkeypatch.setattr(usb_monitor.sys, "frozen", False, raising=False)
    instance_id = 'USB\\VID_1234&PID_5678\\DEVICE WITH "QUOTES"'

    SetupAPIUSBMonitor.launch_elevated_action(
        "disable",
        instance_id,
        "Example device",
        456,
    )

    expected_arguments = [
        os.path.abspath(usb_monitor.__file__),
        "--admin-action",
        "disable",
        instance_id,
        "Example device",
    ]
    assert calls == [
        (
            usb_monitor.sys.executable,
            usb_monitor.subprocess.list2cmdline(expected_arguments),
            456,
        )
    ]


def test_main_dispatches_elevated_device_action(monkeypatch):
    calls = []
    monkeypatch.setattr(
        usb_monitor,
        "run_admin_action",
        lambda *arguments: calls.append(arguments),
    )

    usb_monitor.main(
        ["--admin-action", "disable", "USB\\VID_1234&PID_5678\\DEVICE", "Test device"]
    )

    assert calls == [("disable", "USB\\VID_1234&PID_5678\\DEVICE", "Test device")]

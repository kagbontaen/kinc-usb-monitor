# KINC USB Monitor
<img width="981" height="516" alt="Screenshot 2026-06-05 144723" src="https://github.com/user-attachments/assets/4dcbda3a-ea35-43c7-9ed3-cf7c1f0a9c27" />
A fast USB device monitor for Windows using the SetupAPI (no WMI, no libusb dependencies).

## Features

- **Fast & Lightweight**: Uses Windows SetupAPI directly without WMI overhead
- **Real-time Monitoring**: Detects USB device connections and disconnections
- **Composite Device Notifications**: Deduplicates notifications by VID/PID;
  GUI entries remain separate
- **Notifications**: Desktop notifications for device events (requires `plyer`)
- **Callbacks**: Custom callbacks for `on_connect` and `on_disconnect` events
- **Standalone Executable**: Can be compiled to a standalone .exe with PyInstaller or Nuitka

## Requirements

- Windows OS
- Python 3.7+
- `plyer` (optional, for desktop notifications)

## Installation

```bash
pip install -r requirements.txt
```

## Usage

### As a Module

```python
from setupapi_usb_monitor import SetupAPIUSBMonitor

def on_connect(hwid, name):
    print(f"Device connected: {name}")

def on_disconnect(hwid, name):
    print(f"Device disconnected: {name}")

monitor = SetupAPIUSBMonitor()
monitor.start(on_connect=on_connect, on_disconnect=on_disconnect)
```

### As a Standalone Script

```bash
python setupapi_usb_monitor.py
```

The script opens a desktop window with resizable device columns and a recent
activity table showing the time, event, device, hardware ID, and instance ID.
Right-click a connected device for driver update, uninstall, properties, and
disable actions. Driver updates use the best matching package already in the
local driver store; Properties opens the Windows device-properties dialog for
the selected instance. Uninstall asks separately before deleting the driver
package. Windows prompts for administrator approval when a protected action is
requested. Close the window to stop monitoring.

To run in the terminal instead, pass `-c` or `-C`:

```bash
python setupapi_usb_monitor.py -c
```

Press `Ctrl+C` to stop terminal monitoring.

## Building Standalone Executable

### Using Nuitka

```cmd
python -m nuitka --standalone --onefile --windows-icon-from-ico=icon.ico --include-data-file=icon.ico=icon.ico --windows-product-name="KINC USB Monitor" --product-version=2.0.0.4 --file-version=2.0.0.4 setupapi_usb_monitor.py
```

### Using PyInstaller

```cmd
pyinstaller --onefile --icon=src/icon.ico --name="KINC USB Monitor" setupapi_usb_monitor.py
```
### Running the Standalone Version

```cmd
start /min setupapi_usb_monitor.exe
```

## License

MIT License - see LICENSE file for details

## Author

KINC <kinc7775@gmail.com>

## Notes

When building executables, ensure `src/icon.ico` is available in the resource path for notification icons to display properly.

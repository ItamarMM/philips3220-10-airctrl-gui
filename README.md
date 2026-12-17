> [!WARNING]
> **AC3220/10 display-brightness nudge:** This model's firmware does not return
> status through the usual GET request. When a connection or observation is
> started or restarted, the app may set display brightness (`D03105`) to Off
> (`0`) and then Auto (`101`), and turn the ambient light off (`D03135: 0`) to
> prompt a status update. The display can briefly turn off; the nudge leaves
> brightness in Auto and the light off rather than restoring previous settings.
> If no status arrives, the app retries the sequence once. This is a device
> control write, not a read-only operation.

# Philips 3220/10 AIR Control GUI

A Windows system tray application for managing the Philips AC3220/10 air purifier, offering real-time air quality and filter status monitoring alongside light, fan speed, and timer controls. Available in 33 languages.

<div align="center">

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)
![Platform: Windows](https://img.shields.io/badge/Platform-Windows-0078D6.svg)

![Application dashboard showing air-quality readings and purifier controls](docs/screenshots/dashboard.png)

</div>

## Table of Contents

- [About the Project](#about-the-project)
- [Built With, apart from LLMs/AI](#built-with-apart-from-llmsai)
- [Getting Started](#getting-started)
- [Usage](#usage)
- [Configuration](#configuration)
- [Attribution](#attribution)
- [License and Contact](#license-and-contact)

## About the Project

Philips 3220/10 AIR Control GUI is a compact tray application for controlling
and reading the Philips AC3220/10 over the local network. It uses
[`philips-airctrl`](https://github.com/tinkerologie/philips-airctrl) for the
device protocol and displays the data and controls the purifier reports. A
control is enabled only when the corresponding field is present in the device
status; unavailable app-only features are not simulated.

Features:

- View PM2.5, IAI, humidity, and remaining pre-filter and filter life.
- Control power, child lock, Auto+, purifier modes, fan speeds, display
  brightness, ambient lighting, and the sleep timer when reported by the
  device.
- Switch between purifier modes (Auto, Sleep, Medium, and Turbo) or fan speeds
  1–5.
- Choose a refresh interval of 1, 5, 10, 20, 30, 40, 50, or 60 seconds, or turn
  automatic refresh off. Polling pauses while the panel is hidden and resumes
  with a fresh read when it is opened.
- Use the interface in 33 languages.
- Keep the app in the system tray: left-click to open the panel; right-click
  and choose **Exit** to quit.

The timer offers Off and 1–12 hours; the 30-minute preset is intentionally not
included.

## Built With, apart from LLMs/AI

- Python 3.11+
- [philips-airctrl 1.5.1](https://github.com/tinkerologie/philips-airctrl) —
  Philips purifier CoAP protocol client
- [CustomTkinter 6.0](https://github.com/TomSchimansky/CustomTkinter) — desktop
  interface
- [pystray 0.19.5](https://github.com/moses-palmer/pystray) — system tray
- [Pillow 13](https://python-pillow.org/) — image and icon handling
- [PyInstaller 6.22](https://pyinstaller.org/) — standalone Windows executable

## Getting Started

### Prerequisites

- Windows
- Python 3.11 or newer for running from source or building the executable
- Network access to the purifier and its IP address

The packaged executable does not require a separate Python or package
installation.

### Run the packaged executable

When a GitHub release is available, download the executable from:

[Latest release](https://github.com/ItamarMM/philips3220-10-airctrl-gui/releases/latest)

Run `Philips 3220-10 AIR Control GUI.exe`. The app starts in the system tray.
The executable can also be built locally as described below.

### Run from Python

Clone the repository, create a virtual environment, install the pinned
dependencies, and start the app:

```powershell
git clone https://github.com/ItamarMM/philips3220-10-airctrl-gui.git
cd philips3220-10-airctrl-gui
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

### Build the standalone executable

From the repository root, with the virtual environment activated:

```powershell
.\build.ps1
```

The build script installs the requirements, creates the app icon, and writes
the executable to `dist\Philips 3220-10 AIR Control GUI.exe`.

## Usage

1. Start the app. It stays in the Windows system tray without showing a
   conventional window.
2. Left-click the tray icon to open the dashboard. Enter the purifier's IP
   address in **Connection** and connect.
3. Use the sensor and filter sections to inspect the latest values reported by
   the purifier. Use the controls to change supported modes, fan speed,
   brightness, lighting, or timer.
4. Choose an automatic refresh interval in the row below the header, or select
   **Off**. Refreshing does not overlap an active read or control operation.
5. Choose a language from the flag selector in the upper-right corner. The
   selected language, IP address, refresh interval, and logging preference are
   saved in `%APPDATA%\philips3220-10-airctrl-gui\config.json`.
6. To hide the panel without quitting, click outside it or press `Esc`. To
   quit, right-click the tray icon and select **Exit**.

## Configuration

The app reads and saves `%APPDATA%\philips3220-10-airctrl-gui\config.json`. These are all
the supported options:

| Key | Purpose | Accepted values |
| --- | --- | --- |
| `host` | Purifier IP address on the local network. | An IPv4 or IPv6 address. |
| `refresh_interval` | Automatic refresh period in seconds; `0` disables automatic refresh. | `0`, `1`, `5`, `10`, `20`, `30`, `40`, `50`, or `60`. |
| `language` | Interface language. | `AR`, `BG`, `CS`, `DA`, `NL`, `EN`, `ET`, `FI`, `FR`, `DE`, `HU`, `ID`, `IT`, `JA`, `KO`, `LV`, `LT`, `MS`, `NB`, `FA`, `PL`, `PT`, `RO`, `RU`, `ZH-HANS`, `SK`, `ES`, `SV`, `TH`, `ZH-HANT`, `TR`, `UK`, or `VI`. |
| `logging` | Enables or disables the rotating file log. Restart the app after changing it. | `true` or `false`; defaults to `false` if omitted. |

JSON does not support comments, so these descriptions are documented here
rather than embedded in the configuration file. Logging is disabled by default.
When `logging` is `true`,
operational logs are written to `%APPDATA%\philips3220-10-airctrl-gui\philips3220-10-airctrl-gui.log`
and rotated automatically. When it is `false`, the app does not create or
write the log file. Existing log files are not deleted. The app does not log
sensor readings, control values, or the purifier's IP address.

## Attribution

- Device communication is provided by
  [`philips-airctrl`](https://github.com/tinkerologie/philips-airctrl).
- The interface icons are based on
  [Microsoft Fluent UI System Icons](https://github.com/microsoft/fluentui-system-icons).
  See [`assets/icons/LICENSE.txt`](assets/icons/LICENSE.txt) for their license
  and attribution.
- The language flags are
  [Twemoji](https://github.com/jdecked/twemoji) artwork distributed under
  CC BY 4.0. See [`assets/flags/LICENSE.txt`](assets/flags/LICENSE.txt).

Philips is a trademark of its owner. This project is independent and is not
affiliated with or endorsed by Philips.

## License and Contact

The application code is distributed under the [MIT License](LICENSE), which
permits use, modification, and redistribution subject to retaining the
copyright and permission notices. The software is provided without warranty;
the license also disclaims liability for damages. Third-party assets remain
under their respective licenses.

Maintained by Itamar Mesa Martín @ [https://github.com/ItamarMM/philips3220-10-airctrl-gui](https://github.com/ItamarMM/philips3220-10-airctrl-gui).

For questions or bug reports, open a [GitHub issue](https://github.com/ItamarMM/philips3220-10-airctrl-gui/issues).

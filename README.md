# insighioNode

The core libraries, utilities and application scenario for [insigh.io nodes](https://insigh.io/iot-nodes/) to operate with [insigh.io console](https://console.insigh.io)

The project is based on MicroPython and tested on Pycom and ESP32 devices.

# API reference

A complete description of all the supported APIs along with tutorials can be found in [insigh.io docs](https://docs.insigh.io).

# Install

## Release binaries

Download the [latest release binary](https://github.com/insighio/insighioNode/releases) and extract localy.
The archive can be found in the release assets and its file name is:

- insighio-**\<release-version\>**-**\<commit-hash\>**-**\<board-version\>**.tar.gz
- example: _insighio-v2.2.0-f49e354-esp32s3.tar.gz_

The archive includes the required binaries including a flash script.

The flash script uses [esptool](https://github.com/espressif/esptool) to download the binaries on the board, so before proceeding make sure esptool is installed.

```bash
# 1) power on device into download mode
#    hold "boot" button and click "reset" button. Ready to download the binary

# 2) donwload binaries

bash flash_usb0.sh
#   or
# bash flash.sh /dev/ttyUSB0

# 3) click "reset" button once and wait till the initialization finishes.
#
# 4) When ready the device will light up the RGB led.
#       - If it is the first boot, it will directly enter configuration mode.
#       - If the device is already configured, it will continue the normal execution circle.

```

For extended instructions, see [documentation](https://docs.insigh.io/firmwareapi/flashing/).

## From source code

First thing first, clone repository and get all required submodules:

```bash
git clone https://github.com/insighio/insighioNode

cd insighioNode
git submodule update --init --recursive
```

### Code upload via [Pymakr](https://pycom.io/products/supported-networks/pymakr/)

1. Install Pymakr addon for VSCode or Atom
1. Open project folder `insighioNode/insighioNode`
1. Upload the code

### Code upload via [ampy](https://github.com/scientifichackers/ampy)

[ampy](https://github.com/scientifichackers/ampy) is a command line tool to operate on micropython devices. To upload the code follow the commands:

```bash
cd insighioNode/insighioNode

# for ESP32 devices
ROOT_PATH=""
# for Pycom devices
#ROOT_PATH="/flash"

ampy -p /dev/ttyUSB0 -b 115200 put apps $ROOT_PATH/apps
ampy -p /dev/ttyUSB0 -b 115200 put boot.py $ROOT_PATH/boot.py
ampy -p /dev/ttyUSB0 -b 115200 put lib $ROOT_PATH/lib
ampy -p /dev/ttyUSB0 -b 115200 put main.py $ROOT_PATH/main.py
ampy -p /dev/ttyUSB0 -b 115200 put web_server.py $ROOT_PATH/web_server.py
ampy -p /dev/ttyUSB0 -b 115200 put www $ROOT_PATH/www
```

# Configure

The configuration of the device operation, security keys, network connection etc. can be done through the implemented [Web UI configuration wizard](https://docs.insigh.io/gettingstarted/configuration/).

After following the [Getting Started](https://docs.insigh.io/gettingstarted/) steps, the device will be ready to measure and upload!

## BG600L assisted GPS (XTRA)

For testing on a cellular BG600L device, enable GPS and add
`_MEAS_GPS_XTRA_ENABLE = True` to the device's `apps/demo_console/demo_config.py`.
The equivalent configuration-update key is `meas-gps-xtra-enable`.
This is opt-in; missing/false leaves the existing GPS-first flow unchanged.

Before starting GNSS, the application registers and attaches to cellular service
without opening MQTT/CoAP. It enables XTRA with three-day prediction files,
explicit downloads and XTRA NTP synchronization. Persistent settings are queried
before writing; if changed, the modem is rebooted once and the settings verified.
The configured cellular APN and IP family (`IP` or `IPV6`) are used for XTRA.
Existing transfer sessions are closed before preparation and reconnected by the
normal upload path.

Valid cached assistance with XTRA UTC time is reused. Otherwise the modem manages
time acquisition, download and injection without storing a file on the MCU.
Downloads wait up to 80 seconds for the completion URC, covering the documented
35-second time-acquisition and download stages; restoring time for a valid cached
file waits up to 40 seconds without requiring a download URC. These limits exclude
normal cellular registration/attachment time. Errors are
logged and GPS acquisition is still attempted. GNSS priority is restored before
positioning; transfer sessions are established afterward in WWAN priority.

For comparison, inspect `gps_xtra_ready` (preparation succeeded, not proof the
receiver used assistance), `gps_xtra_dur` (network/assistance preparation in ms),
`gps_dur` (existing position polling time), and `gps_total_dur` (the complete GPS
call including preparation/start/stop). Compare cold starts, cached starts, no
network, and assistance-server/NTP failures under similar sky conditions. Verify
cache/time retention across the actual modem power-off cycle and server access
through your SIM/APN. A successful download does not guarantee a faster fix.

Setting the flag false disables application-side preparation, but does not erase
cached assistance or undo the modem's persistent XTRA setting. For a strictly
unassisted comparison, disable XTRA with `AT+QGPSXTRA=0` and reboot the modem.
Do not routinely erase assistance with `AT+QGPSDEL`.

# Future Work

- Security enhancements (TLS)
- < Name your desired feature! >

# Issues

In case of bug reports or feature requests feel free to open an [issue](https://github.com/insighio/insighioNode/issues).

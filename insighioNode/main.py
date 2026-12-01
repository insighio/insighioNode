import sys

sys.path.clear()
sys.path.append("/lib")
sys.path.append(".frozen")
sys.path.append("")

from utime import ticks_ms
import logging

# logging.setLevel(logging.ERROR)
logging.setLevel(logging.DEBUG)
logging.debug("start timestamp: " + str(ticks_ms()))

# main.py -- put your code here!
import device_info
import gpio_handler

##################################################################
# Device Setup
if device_info.get_main_version() == device_info._MAIN_VERSION_V1:
    gpio_handler.set_pin_value(12, 1)  # Enable external sensors

device_info.initialize_led()
device_info.blink_led(0x252525)

import utils
import machine
import gc
from device_info import rtc

rtc.update_time_from_rtc()

demo_config_exists = False
try:
    import apps.demo_console.demo_config as cfg

    demo_config_exists = True
except Exception as e:
    logging.exception(e, "Configuration error")
    CONFIG_FILE = "/apps/demo_console/demo_config.py"
    if utils.existsFile(CONFIG_FILE) and utils.existsFile(CONFIG_FILE + ".prev"):
        logging.info("Reverting configuration to previous...")
        utils.copyFile(CONFIG_FILE + ".prev", CONFIG_FILE)
        logging.info("Deleting config backup")
        utils.deleteFile(CONFIG_FILE + ".prev")
        utils.writeToFlagFile("/config_reverted", "reverted")
        logging.info("Config revert done...")

        machine.reset()
    else:
        logging.error("Device never configured")

device_info.enable_watchdog(getattr(cfg, "_WD_PERIOD", 120) if demo_config_exists else 120)


charger_current_set = False
if demo_config_exists and hasattr(cfg, "_SYSTEM_SETTINGS"):
    try:
        import json

        _system_settings = {}
        _system_settings = json.loads(cfg._SYSTEM_SETTINGS)

        if _system_settings and "loggingLevel" in _system_settings:
            try:
                logging.setLevelByName(_system_settings["loggingLevel"])
            except Exception as e:
                logging.exception(e, "Error setting logging level")
                pass

        if _system_settings and "enableChargingLowCurrent" in _system_settings:
            try:
                if _system_settings["enableChargingLowCurrent"]:
                    device_info.bq_charger_exec(device_info.bq_charger_set_low_charging_current)
                    charger_current_set = True
            except Exception as e:
                logging.exception(e, "Error setting charging low current")
    except Exception as e:
        logging.exception(e, "Error loading system settings")

if not charger_current_set:
    try:
        device_info.bq_charger_exec(device_info.bq_charger_set_high_charging_current)
    except Exception as e:
        logging.exception(e, "Error setting charging high current")

if demo_config_exists and hasattr(cfg, "_NOTIFICATION_LED_ENABLED"):
    try:
        device_info.set_led_enabled(cfg._NOTIFICATION_LED_ENABLED)
    except:
        pass

##################################################################
# run cleanup for www files

# List all files in /www recursively
all_www_files = utils.list_files_recursive("/www")

# Read allowed files from /www_files.txt
allowed_files = None
try:
    with open("/www_files.txt") as f:
        allowed_files = []
        allowed_files = [line.strip() for line in f if line.strip()]
except Exception as e:
    logging.debug("No /www_files.txt file found")

if allowed_files is not None:
    # Delete files not listed in /www_files.txt
    for file_path in all_www_files:
        if file_path not in allowed_files:
            utils.deleteFile(file_path)

####################################################################################
rstCause = device_info.get_reset_cause()
logging.info("Reset cause: " + str(rstCause))

ENABLE_BOOTSTRAP = False
if rstCause == 0 or rstCause == 1 or not demo_config_exists:
    ####################################################################################
    # Bootstrap check

    if ENABLE_BOOTSTRAP and not demo_config_exists:
        logging.info("Trying to get device auth from bootstrap")
        import apps.demo_console.scenario as scenario

        scenario.executeBootstrap()

    ####################################################################################
    # WebUI initialization
    logging.info("Starting Web server")
    gc.collect()
    try:
        import web_server

        web_server.start(60000 if demo_config_exists else -1)
        del sys.modules["web_server"]
    except Exception as e:
        logging.debug(e, "web server error")
    gc.collect()

####################################################################################
# NUCLEAR RESET RECOVERY PROCEDURE (Multi-stage ULP recovery)
# This 3-stage procedure is REQUIRED for ULP to recover from stuck state:
#
# Stage 1: execute_ulp_reset() in scenario_pcnt_ulp.py
#          - Detects heartbeat malfunction
#          - Sets 'nuclear' flag
#          - Triggers soft_reset -> brings us here to Stage 2
#
# Stage 2: This section ("nuclear" flag detected)
#          - Runs reset_ulp_nuclear() to perform hardware RTC/ULP reset
#          - Clears state files
#          - Sets 'after_nuclear' flag
#          - Triggers deepsleep -> brings us to Stage 3
#
# Stage 3: This section ("after_nuclear" flag detected)
#          - Performs final soft_reset
#          - Device starts fresh with clean ULP state
#          - ULP can now initialize and run normally
####################################################################################

last_reset_reason = utils.readFromFlagFile("/last_reset_reason")
if last_reset_reason == "nuclear":
    logging.error("=" * 70)
    logging.error(" NUCLEAR RESET STAGE 2/3: Performing hardware ULP reset")
    from apps.demo_console import scenario_pcnt_ulp

    scenario_pcnt_ulp.reset_ulp_nuclear()

    # Clean up state files
    utils.deleteFlagFile(scenario_pcnt_ulp.RESET_IN_PROGRESS_FILE)
    utils.deleteFlagFile(scenario_pcnt_ulp.HEARTBEAT_FLAG_FILE)
    utils.deleteFlagFile(scenario_pcnt_ulp.HEARTBEAT_CHECKS_FLAG_FILE)
    utils.deleteFlagFile(scenario_pcnt_ulp.LAST_RESET_REASON_FLAG_FILE)
    utils.deleteFlagFile(scenario_pcnt_ulp.ULP_REQUIRED_WDT_RESET_FLAG_FILE)

    utils.writeToFlagFile("/last_reset_reason", "after_nuclear")

    logging.error(" STAGE 2 complete. Entering deepsleep before final reset...")
    logging.error("=" * 70)
    machine.deepsleep(1)

elif last_reset_reason == "after_nuclear":
    logging.error("=" * 70)
    logging.error(" NUCLEAR RESET STAGE 3/3: Final soft_reset")
    utils.deleteFlagFile("/last_reset_reason")

    machine.soft_reset()  # Final reset - ULP will initialize cleanly after this

# in case a temp config has been generated and webserver timeout occurs before
# deleting it
try:
    import uos

    uos.remove("/apps/demo_temp_config.py")
except:
    pass

try:
    import apps.demo_console.scenario as scenario

    scenario.execute()
except Exception as e:
    logging.exception(e, "Error executing scenario")
    # write exception to a file for debugging
    try:
        with open("/error_log.txt", "w") as f:
            f.write(str(e) + "\n")
    except:
        pass

    import uos

    # Remove package checksum to factory reset
    uos.remove("/package.md5")

    machine.reset()

import network

import sys
from external import tinyweb

import device_info
from device_info import get_hw_module_version, get_device_id, get_hw_module_version, set_led_enabled, set_led_color, wdt_reset
from utime import ticks_ms, ticks_diff, ticks_add, sleep_ms
import logging
import uasyncio
import utils
import machine

insighioSettings = None
wlan = None
app = None

hw_version = get_hw_module_version()


def populateAvailableNets():
    available_nets = []
    logging.info("Initializing WiFi APs in range")
    wlan = None
    try:
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        nets = wlan.scan()
        wlan.active(False)
        # nets = nets[: min(10, len(nets))]
    except Exception as e:
        logging.exception(e, "WiFi scan failed. Will provide empty SSID list")
        nets = []

    for net in nets:
        tmpObj = {}
        tmpObj["ssid"] = net[0].decode("utf-8")
        tmpObj["rssi"] = net[3]
        available_nets.append(tmpObj)
    return available_nets


ssidCustom = "insigh-" + get_device_id()[0][-4:]
logging.info("SSID: " + ssidCustom)
logging.info("Original device id: " + get_device_id()[0])


class DevID:
    def get(self, data):
        logging.debug("[web-server][GET]: /devid")
        return {
            "id": get_device_id()[0],
            "hw_module": get_hw_module_version(),
        }, 200


class Version:
    def get(self, data):
        logging.debug("[web-server][GET]: /version")
        import srcInfo

        return {
            "branch": srcInfo.branch,
            "commit": srcInfo.commit,
        }, 200


class Login:
    def post(self, data):
        logging.debug("[web-server][POST]: /login")
        try:
            username = data.get("username", "")
            password = data.get("password", "")

            # Validate credentials
            if username == "admin" and password == "insighiodev":
                return {"success": True}, 200
            else:
                return {"success": False, "message": "Invalid credentials"}, 401
        except Exception as e:
            logging.exception(e, "Error during login")
            return {"success": False, "message": "Login error"}, 500


class Settings:
    def get(self, data):
        global insighioSettings

        logging.debug("[web-server][GET]: /settings, params: [{}]".format(data))

        if not insighioSettings:
            insighioSettings = {}
            from utils import configuration_handler

            try:
                insighioSettings = configuration_handler.get_config_values(False)
            except Exception as e:
                logging.exception(e, "Unable to retrieve old configuration")

            insighioSettings["hw_module"] = hw_version
            insighioSettings["board_mac"] = get_device_id()[0]

        if data.get("update_wifi_list") == "1":
            insighioSettings["wifiAvailableNets"] = populateAvailableNets()
        else:
            insighioSettings["wifiAvailableNets"] = []

        import ujson

        res = None
        try:
            res = ujson.dumps(insighioSettings, separators=(",", ":"))
        except:
            pass

        if res is None:
            try:
                res = ujson.dumps(insighioSettings)
            except:
                pass

        if res is not None:
            res_bytes = res.encode("utf-8")
            logging.debug("Settings: " + res)
        return res_bytes, 200


class RawWeightIdle:
    def get(self, data):
        logging.debug("[web-server][GET]: /raw-weight-idle")

        from sensors import hx711

        txpower_save = None
        try:
            txpower_save = wlan.config("txpower")
            logging.debug("wlan.config(txpower): {}".format(txpower_save))
            wlan.config(txpower=5)
        except:
            logging.error("txpower not supported")

        if hw_version == device_info._CONST_ESP32 or hw_version == device_info._CONST_ESP32_WROOM:
            raw_val = hx711.get_reading(4, 33, 12, None, None, 25, True)
        elif hw_version == device_info._CONST_ESP32S3:
            raw_val = hx711.get_reading(5, 4, 8, None, None, 6, True)

        if txpower_save is not None:
            wlan.config(txpower=txpower_save)

        logging.debug("raw val about to return: " + str(raw_val))
        return {"raw": raw_val}, 200


class Config:
    def convert_params_to_string(self, data):
        queryString = ""
        try:
            for key in data["queryParams"].keys():
                if key in data["encodedParams"]:
                    queryString += "{}={}&".format(key, data["encodedParams"][key])
                else:
                    queryString += "{}={}&".format(key, data["queryParams"][key])
            if queryString != "":
                queryString = queryString[0:-1]
        except Exception as e:
            logging.exception(e, "convert_params_to_string")
        return queryString

    def post(self, data):
        print("received configuration")

        import utils

        logging.debug("about to save queryParams: {}".format(data["queryParams"]))
        try:
            from utils import configuration_handler

            error_details = {}
            conf_status = configuration_handler.apply_configuration(
                data["queryParams"],
                configuration_handler.config_file,
                data["requestFileSystemOptimization"] == "true",
                error_details,
            )
            if conf_status:
                utils.writeToFlagFile("/configLog", self.convert_params_to_string(data))
                return {}, 200
            else:
                return {"error": error_details.get("code", "configuration_apply_failed")}, 500
        except Exception as e:
            logging.exception(e, "Error applying configuration")
            return {"error": "configuration_apply_failed"}, 500


class ConfigTemp:
    def post(self, data):
        print("[temp] received config data: {}".format(data))

        try:
            from utils import configuration_handler

            conf_status = configuration_handler.apply_configuration(data["queryParams"], "/apps/demo_temp_config.py", False)
            if conf_status:
                return {}, 200
            else:
                return {}, 500
        except Exception as e:
            logging.exception(e, "Error applying configuration")
            return {}, 500


class LockedMeasurements:
    def get(self, data):
        from utils import locked_measurements

        try:
            return locked_measurements.load(), 200
        except (OSError, ValueError) as e:
            logging.error("Unable to read locked measurements: {}".format(e))
            return {"error": "Unable to read locked measurements"}, 500

    def post(self, data):
        from utils import locked_measurements

        if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
            logging.error("Invalid locked measurements request")
            return {"error": "Invalid locked measurements request"}, 400
        if not data["enabled"]:
            return {}, 200
        try:
            locked_measurements.save(data.get("measurements"))
            return {}, 200
        except ValueError as e:
            logging.error("Invalid locked measurements: {}".format(e))
            return {"error": "Invalid locked measurements"}, 400
        except OSError as e:
            logging.error("Unable to save locked measurements: {}".format(e))
            return {"error": "Unable to save locked measurements"}, 500

    # implement /api/time endpoint get the epoch time from the client
    # in the form of a JSON object: { "epoch": 1625247600 }
    # @app.route("/api/time", methods=["POST"])


class SystemTime:
    def post(self, data):
        logging.debug("[web-server]: /api/time")
        from machine import RTC
        from utime import localtime

        ESP32_TIME_OFFSET = 946684800

        try:
            if "epoch" in data:
                epoch_time = int(data["epoch"])
                tm = localtime(epoch_time - ESP32_TIME_OFFSET)
                rtc = RTC()
                rtc.datetime((tm[0], tm[1], tm[2], tm[6] + 1, tm[3], tm[4], tm[5], 0))  # year, month, day, weekday, hour, min, sec, ms
                logging.debug("RTC updated to: {}".format(rtc.datetime()))
                return {}, 200
            else:
                logging.error("No 'epoch' field in request")
                return {}, 400
        except Exception as e:
            logging.exception(e, "Error parsing JSON in /api/time")
            return {}, 400


class ModemConnectionInfo:
    def post(self, data):
        logging.debug("[web-server]: /api/modem_info")

        from lib.networking import cellular

        _UC_IO_RADIO_ON = 13
        _UC_IO_PWRKEY = 10
        _UC_UART_MODEM_TX = 15
        _UC_UART_MODEM_RX = 16

        cellular.set_pins(
            _UC_IO_RADIO_ON,
            _UC_IO_PWRKEY,
            _UC_UART_MODEM_TX,
            _UC_UART_MODEM_RX,
        )

        # create a dummy configuration
        class DummyCfg:
            def __init__(self):
                print("data: {}".format(data))
                self._IP_VERSION = data["IP"]
                self._CELLULAR_TECHNOLOGY = data["technology"]
                self._APN = data["apn"]
                try:
                    self._CELLULAR_MCC_MNC = data["mcc_mnc"]
                except Exception:
                    self._CELLULAR_MCC_MNC = None
                self._MAX_ATTACHMENT_ATTEMPT_TIME_SEC = 120
                self._MAX_CONNECTION_ATTEMPT_TIME_SEC = 120

        cfg = DummyCfg()
        print("_CELLULAR_MCC_MNC: {}".format(cfg._CELLULAR_MCC_MNC))
        status, init_duration, activation_duration, attachment_duration, connection_duration = cellular.connect(cfg)

        rssi = None
        rsrp = None
        rsrq = None
        if status == cellular.MODEM_CONNECTED:
            logging.debug("Modem connected successfully")
            modem_instance = cellular.get_modem_instance()
            rssi = modem_instance.get_rssi()
            rsrp, rsrq = modem_instance.get_extended_signal_quality()
            mcc, mnc = modem_instance.get_registered_mcc_mnc()
            tech_id = modem_instance.technology_id

            technology_str = "GSM" if tech_id == 0 else "NBIoT" if tech_id == 9 else "LTE-M" if tech_id == 8 else "Unknown"
        else:
            logging.debug("Modem connection failed with status: {}".format(status))
            rssi = -120
            rsrp = -141
            rsrq = -20
            mcc = 0
            mnc = 0
            technology_str = "Unknown"

        # status_str = {
        #     cellular.MODEM_NOT_INITIALIZED: "MODEM_NOT_INITIALIZED",
        #     cellular.MODEM_INITIALIZATION_FAILED: "MODEM_INITIALIZATION_FAILED",
        #     cellular.MODEM_SIM_NOT_DETECTED: "MODEM_SIM_NOT_DETECTED",
        #     cellular.MODEM_SIM_PIN_REQUIRED: "MODEM_SIM_PIN_REQUIRED",
        #     cellular.MODEM_NETWORK_REGISTRATION_FAILED: "MODEM_NETWORK_REGISTRATION_FAILED",
        #     cellular.MODEM_ACTIVATION_FAILED: "MODEM_ACTIVATION_FAILED",
        #     cellular.MODEM_CONNECTION_FAILED: "MODEM_CONNECTION_FAILED",
        #     cellular.MODEM_CONNECTED: "MODEM_CONNECTED",
        # }
        status_str = ""
        if status == cellular.MODEM_DETTACHED:
            status_str = "disconnected"
        elif status == cellular.MODEM_ACTIVATED:
            status_str = "activated"
        elif status == cellular.MODEM_ATTACHED:
            status_str = "attached"
        elif status == cellular.MODEM_CONNECTED:
            status_str = "connected"
        else:
            status_str = "unknown"

        response_dict = {
            "status": status_str,
            "initialization_duration": init_duration,
            "activation_duration": activation_duration,
            "attachment_duration": attachment_duration,
            "connection_duration": connection_duration,
            "rssi": rssi,
            "rsrp": rsrp,
            "rsrq": rsrq,
            "mcc": mcc,
            "mnc": mnc,
            "technology": technology_str,
        }

        return response_dict, 200


def rebootThread():
    sleep_ms(2000)
    machine.reset()


def requestReboot():
    import _thread

    _thread.start_new_thread(rebootThread, ())


class UploadOTA:
    def post(self, data):
        logging.debug("[web-server]: /api/upload_ota")

        # In class-based resources, 'data' contains the raw request body (binary data)
        if not data or len(data) == 0:
            logging.error("No data received in upload")
            return {"error": "no data"}, 400

        size = len(data)
        logging.debug("Receiving OTA file with size: {} bytes".format(size))

        # Use fixed filename - actual name doesn't matter
        filename = "ota_upload.tar"

        from apps.demo_console import ota

        if not ota.hasEnoughFreeSpace(int(size)):
            logging.error("Not enough free space for OTA file")
            return {"error": "not enough space"}, 500

        downloaded_file = "/" + filename
        logging.debug("Saving OTA file to: {}".format(downloaded_file))

        # Write the file data
        try:
            with open(downloaded_file, "wb") as f:
                f.write(data)
            logging.debug("OTA file saved, {} bytes written".format(size))
        except Exception as e:
            logging.exception(e, "Error writing OTA file")
            return {"error": "error writing file"}, 500

        from apps.demo_console import apply_ota

        logging.debug("Applying OTA update...")
        applied = apply_ota.do_apply(downloaded_file)

        if not applied:
            logging.error("Failed to apply OTA update")
            return {"error": "failed to apply ota"}, 500

        import utils

        utils.writeToFlagFile("/ota_applied_flag", "done")

        logging.info("OTA applied successfully, rebooting...")

        # Schedule reboot after response is sent
        requestReboot()

        # This won't be reached but needed for proper return
        return {"success": True}, 200


class UploadConfig:
    def post(self, data):
        logging.debug("[web-server]: /api/upload_config")

        # In class-based resources, 'data' contains the raw request body (binary data)
        if not data or len(data) == 0:
            logging.error("No data received in upload")
            return {"error": "no data"}, 400

        size = len(data)
        logging.debug("Receiving config file with size: {} bytes".format(size))

        # Save to a temporary file first
        temp_config_file = "/uploaded_config.py"
        logging.debug("Saving config file to: {}".format(temp_config_file))

        # Write the file data
        try:
            with open(temp_config_file, "wb") as f:
                f.write(data)
            logging.debug("Config file saved, {} bytes written".format(size))
        except Exception as e:
            logging.exception(e, "Error writing config file")
            return {"error": "error writing file"}, 500

        # Now read the configuration from the uploaded file and return as JSON
        try:
            from utils import configuration_handler

            # Temporarily set the config file to the uploaded one
            original_config_file = configuration_handler.config_file
            configuration_handler.config_file = temp_config_file

            # Reload the configuration module
            import sys

            module_path = configuration_handler.getModulePathFromFile(temp_config_file)

            # Load the uploaded config module
            exec("import {} as uploaded_cfg".format(module_path.replace("/uploaded_config", "uploaded_config")))

            # Get config values by reading the file directly
            settings = {}

            # Read and execute the uploaded config to get values
            with open(temp_config_file, "r") as f:
                config_content = f.read()

            # Create a namespace to execute the config
            config_namespace = {}
            exec(config_content, config_namespace)

            # Extract configuration values using the configDict mapping
            for key in configuration_handler.configDict.keys():
                web_ui_key = configuration_handler.configDict[key]
                if key in config_namespace:
                    value = config_namespace[key]
                    if isinstance(value, (int, float, str)):
                        settings[web_ui_key] = str(value)
                        if settings[web_ui_key] == "None":
                            settings[web_ui_key] = ""
                    elif isinstance(value, bool):
                        settings[web_ui_key] = str(value).lower()
                    elif value is None:
                        settings[web_ui_key] = ""
                    elif isinstance(value, dict):
                        import ujson

                        settings[web_ui_key] = ujson.dumps(value)

            # Extract protocol config if available
            try:
                if "get_protocol_config" in config_namespace:
                    proto_config = config_namespace["get_protocol_config"]()
                    settings["insighio_channel"] = proto_config.message_channel_id
                    settings["insighio_control_channel"] = proto_config.control_channel_id
                    settings["insighio_id"] = proto_config.thing_id
                    settings["insighio_key"] = proto_config.thing_token
            except:
                pass

            # Extract WiFi config if available
            try:
                if "_CONF_NETS" in config_namespace:
                    ssid = list(config_namespace["_CONF_NETS"].keys())[0]
                    settings["wifi_ssid"] = ssid
                    settings["wifi_pass"] = config_namespace["_CONF_NETS"][ssid]["pwd"]
            except:
                pass

            # Restore original config file
            configuration_handler.config_file = original_config_file

            # Clean up temp file
            import utils

            utils.deleteFile(temp_config_file)

            logging.debug("Config uploaded and parsed successfully")
            return settings, 200

        except Exception as e:
            logging.exception(e, "Error parsing uploaded config file")
            # Restore original config file
            try:
                from utils import configuration_handler

                configuration_handler.config_file = original_config_file
            except:
                pass
            # Clean up temp file
            try:
                import utils

                utils.deleteFile(temp_config_file)
            except:
                pass
            return {"error": "error parsing config"}, 500


class ModemNearbyNetworks:
    def get(self, data):
        logging.debug("[web-server]: /api/modem_nearby_networks")

        from lib.networking import cellular

        _UC_IO_RADIO_ON = 13
        _UC_IO_PWRKEY = 10
        _UC_UART_MODEM_TX = 15
        _UC_UART_MODEM_RX = 16

        cellular.set_pins(
            _UC_IO_RADIO_ON,
            _UC_IO_PWRKEY,
            _UC_UART_MODEM_TX,
            _UC_UART_MODEM_RX,
        )

        m = cellular.get_modem_instance()
        if m is None:
            logging.error("No modem instance available")
            return {"networks": []}, 200

        operator_list = m.get_operator_list()

        response_dict = {"networks": operator_list}

        return response_dict, 200


class DeviceMeasurements:
    # global wlan

    def get(self, data):
        try:
            from sensors import hx711

            hx711.deinit_instance()

            import sys

            for s in sys.modules:
                if s.startswith("apps.demo_console."):
                    logging.debug("removing module: {}".format(s))
                    del sys.modules[s]

            for s in sys.modules:
                if s.startswith("apps"):
                    logging.debug("removing module: {}".format(s))
                    del sys.modules[s]

            from apps.demo_console import scenario_utils

            res = scenario_utils.get_measurements()

            # in case a temp config has been generated and webserver timeout before
            # deleting it
            try:
                import uos

                uos.rename("/apps/demo_temp_config.py", "/apps/demo_temp_config_web_config.py")
            except:
                pass

            return res, 200
        except Exception as e:
            logging.exception(e, "Error applying configuration")
            return {}, 500


class WiFiList:
    def get(self, data):
        result = {}
        result["wifiAvailableNets"] = populateAvailableNets()
        import ujson

        res = None
        try:
            res = ujson.dumps(result, separators=(",", ":"))
        except:
            pass

        if res is None:
            try:
                res = ujson.dumps(result)
            except:
                pass

        if res is not None:
            res_bytes = res.encode("utf-8")
            logging.debug("wifi list: " + res)
        return res_bytes, 200


async def server_loop(server_instance, timeoutMs):
    server_instance.run(host="192.168.4.1", port=80, loop_forever=False)
    logging.info("Web UI started")

    purple = 0x4C004C

    set_led_enabled(True)
    set_led_color(purple)

    wdt_reset()

    # Main program loop until keyboard interrupt,
    try:
        start_time = ticks_ms()
        end_time = ticks_add(start_time, timeoutMs)

        print("webserver: timeoutMs: {}, start_time: {}, end_time: {}".format(timeoutMs, start_time, end_time))

        is_connected = False
        cnt = 0
        while 1:
            is_connected = wlan.isconnected()
            # if is_connected:
            #     print("_", end='')
            # else:
            #     print(".", end='')

            # if is_connected:
            #     keep_active_after_connection = True

            if timeoutMs <= 0 or (not is_connected and ticks_diff(end_time, ticks_ms()) > 0) or is_connected:
                pass
            else:
                break

            if cnt % 10 == 0:
                wdt_reset()
                set_led_color(purple)
            else:
                if not is_connected:
                    set_led_color("black")

            cnt += 1
            await uasyncio.sleep_ms(100)
    except KeyboardInterrupt:
        pass


def start(timeoutMs=120000):
    global wlan
    global app
    logging.info("\n\n** Init WLAN mode and WAP2")
    wdt_reset()
    wlan = network.WLAN(network.AP_IF)
    wlan.active(True)
    wlan.config(essid=ssidCustom)  # set the ESSID of the access point
    wlan.config(password="insighiodev")
    wlan.config(authmode=3)  # 3 -- WPA2-PSK
    wlan.config(max_clients=1)  # set how many clients can connect to the network

    wdt_reset()

    app = tinyweb.webserver(10, 6, 16, False)

    # Add middleware to add cache-busting headers to all responses
    # @app.middleware
    # async def add_cache_headers(req, resp):
    #     resp.add_header("Cache-Control", "no-cache, no-store, must-revalidate")
    #     resp.add_header("Pragma", "no-cache")
    #     resp.add_header("Expires", "0")

    def get_content_type(file_name):
        if file_name.endswith("css"):
            return "text/css"
        elif file_name.endswith("js"):
            return "application/javascript"
        elif file_name.endswith("png"):
            return "image/png"
        else:
            return ""

    ############################################################################
    # callback registration
    # Index page
    @app.route("/")
    async def index(req, resp):
        # Just send file
        logging.debug("[web-server]: /")

        # Add cache-busting headers manually for file responses
        resp.add_header("Cache-Control", "no-cache, no-store, must-revalidate")
        resp.add_header("Pragma", "no-cache")
        resp.add_header("Expires", "0")

        if utils.existsFile("www/index.html.gz"):
            await resp.send_file("www/index.html.gz", content_encoding="gzip")
        else:
            await resp.send_file("www/index.html")

    @app.route("/<fn>")
    async def httpfiles_main(req, resp, fn):
        # Just send file
        logging.debug("[web-server]: /{}".format(fn))

        # Add cache-busting headers
        resp.add_header("Cache-Control", "no-cache, no-store, must-revalidate")
        resp.add_header("Pragma", "no-cache")
        resp.add_header("Expires", "0")

        file_path = "www/{}".format(fn)
        file_path_compressed = file_path + ".gz"
        if utils.existsFile(file_path_compressed):
            await resp.send_file(file_path_compressed, content_type=get_content_type(fn), content_encoding="gzip")
        else:
            await resp.send_file("www/{}".format(fn), content_type=get_content_type(fn))

    @app.route("/assets/<fn>")
    async def httpfiles_assets(req, resp, fn):
        # Just send file
        logging.debug("[web-server]: /assets/{}".format(fn))

        # Add cache-busting headers
        resp.add_header("Cache-Control", "no-cache, no-store, must-revalidate")
        resp.add_header("Pragma", "no-cache")
        resp.add_header("Expires", "0")

        file_path = "www/assets/{}".format(fn)
        file_path_compressed = file_path + ".gz"

        if utils.existsFile(file_path_compressed):
            await resp.send_file(file_path_compressed, content_type=get_content_type(fn), content_encoding="gzip")
        else:
            await resp.send_file(file_path, content_type=get_content_type(fn))

    # @app.route("/js/<fn>")
    # async def files_js(req, resp, fn):
    #     logging.debug("[web-server]: /js/{}".format(fn))
    #     await resp.send_file("www/js/{}".format(fn), content_type="application/javascript")
    #     # await resp.send_file('www/js/{}.gz'.format(fn),
    #     #                      content_type='application/javascript',
    #     #                      content_encoding='gzip')
    #
    # # The same for css files - e.g.
    # # Raw version of bootstrap.min.css is about 146k, compare to gzipped version - 20k
    # @app.route("/css/<fn>")
    # async def files_css(req, resp, fn):
    #     logging.debug("[web-server]: /css/{}".format(fn))
    #     await resp.send_file("www/css/{}.gz".format(fn), content_type="text/css", content_encoding="gzip")
    #
    # # Images
    # @app.route("/img/<fn>")
    # async def files_images(req, resp, fn):
    #     logging.debug("[web-server]: /img/{}".format(fn))
    #     await resp.send_file("www/img/{}".format(fn), content_type="image/png")

    @app.resource("/reboot", method="POST")
    async def reboot(data):
        logging.debug("[web-server]: /reboot")
        requestReboot()
        return {}, 200

    @app.resource("/clear_measurements", method="POST")
    async def clear_measurements(data):
        logging.debug("[web-server]: /clear_measurements")

        try:
            import utils

            utils.deleteFlagFile("/measurements.log")
            return {}, 200
        except Exception as e:
            logging.exception(e, "Error clearing measurements")
            return {}, 500

    @app.resource("/factory_reset", method="POST")
    async def factory_reset(data):
        logging.debug("[web-server]: /factory_reset")

        returnCode = 500
        try:
            utils.deleteFile("/package.md5")
            utils.writeToFlagFile("/ota_applied_flag", "")

            returnCode = 200
        except Exception as e:
            logging.exception(e, "Error during factory reset")

        requestReboot()

        return {}, returnCode

    @app.route("/api/download_config", methods=["GET"])
    async def api_download_config(req, resp):
        """Download device configuration file"""
        logging.debug("[web-server][GET]: /api/download_config")

        config_file = "/apps/demo_console/demo_config.py"

        try:
            if not utils.existsFile(config_file):
                logging.error("Config file not found: {}".format(config_file))
                await resp.error(404, "Configuration file not found")
                return

            # Get device MAC address for filename
            device_mac = get_device_id()[0]
            filename = "config_{}.py".format(device_mac)

            # Set response headers for file download
            resp.add_header("Content-Type", "text/x-python")
            resp.add_header("Content-Disposition", 'attachment; filename="{}"'.format(filename))

            # Send the file
            await resp.send_file(config_file, content_type="text/x-python")

        except Exception as e:
            logging.exception(e, "Error downloading configuration")
            await resp.error(500)

    @app.route("/api/saved_meas", methods=["GET"])
    async def api_saved_meas(req, resp):
        """Stream raw measurement data directly to client without parsing"""
        logging.debug("[web-server][GET]: /saved_meas")
        import utils
        import ujson

        try:
            # Set response headers for streaming download
            resp.add_header("Content-Type", "application/octet-stream")
            resp.add_header("Content-Disposition", 'attachment; filename="measurements.log"')

            logging.debug("start_html: before")
            await resp.start_html()
            logging.debug("start_html: after")

            # Helper to stream file chunks
            async def stream_file(file_path):
                """Stream file content in chunks"""
                try:
                    if not utils.existsFlagFile(file_path):
                        return

                    full_path = utils.decorateFlagPath(file_path)
                    chunks = utils.readFromFile(full_path, chunked=True)

                    for chunk in chunks:
                        chunk_bytes = chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
                        await resp.send(chunk_bytes)

                except Exception as e:
                    logging.exception(e, "Error streaming file: {}".format(file_path))

            # Stream metadata header (device ID and keys placeholder)
            device_id = get_device_id()[0]
            header = {"device_id": device_id, "format": "newline-delimited-json"}
            await resp.send(("### METADATA ###\n" + ujson.dumps(header) + "\n### DATA ###\n").encode("utf-8"))

            # Stream unfinished upload measurements first
            logging.debug("About to upload measurements.log.up")
            await stream_file("/measurements.log.up")

            # Add separator if both files exist
            if utils.existsFlagFile("/measurements.log.up") and utils.existsFlagFile("/measurements.log"):
                await resp.send(b"\n")

            # Stream main measurements log
            logging.debug("About to upload measurements.log")
            await stream_file("/measurements.log")

        except Exception as e:
            logging.exception(e, "Error streaming measurements")
            await resp.error(500)

    app.add_resource(Config, "/save-config")
    app.add_resource(ConfigTemp, "/save-config-temp")
    app.add_resource(LockedMeasurements, "/locked_measurements")
    app.add_resource(DeviceMeasurements, "/device_measurements")
    app.add_resource(DevID, "/devid")
    app.add_resource(Login, "/login")
    app.add_resource(ModemConnectionInfo, "/api/modem_info")
    app.add_resource(ModemNearbyNetworks, "/api/modem_nearby_networks")
    app.add_resource(RawWeightIdle, "/raw-weight-idle")
    app.add_resource(Settings, "/settings")
    app.add_resource(SystemTime, "/api/time")
    app.add_resource(UploadConfig, "/api/upload_config")
    app.add_resource(UploadOTA, "/api/upload_ota")
    app.add_resource(Version, "/version")
    app.add_resource(WiFiList, "/update_wifi_list")

    try:
        uasyncio.run(server_loop(app, timeoutMs))
    except Exception as e:
        logging.exception(e, "web server exception")
    finally:
        uasyncio.get_running_loop().close()

    from sensors import hx711

    hx711.deinit_instance()

    set_led_color("black")

    try:
        app.shutdown()

    except Exception as e:
        logging.exception(e, "failed to shutdown web server properly")

    set_led_color("black")

    wlan.active(False)
    logging.info("Bye\n")


# to delete - 3

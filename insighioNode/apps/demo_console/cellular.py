from networking import cellular
from external.kpn_senml.senml_pack_json import SenmlPackJson
from external.kpn_senml.senml_record import SenmlRecord
from external.kpn_senml.senml_unit import SenmlUnits
from external.kpn_senml.senml_unit import SenmlSecondaryUnits
import logging
from utime import sleep_ms, ticks_ms, ticks_diff
from .dictionary_utils import set_value, set_value_float, set_value_int

from device_info.rtc import system_time

transfer_client = None
transfer_secondary_client = None
mqtt_connected = False

is_secondary_transfer_protocol_enabled = False


def init(cfg):
    global is_secondary_transfer_protocol_enabled
    cellular.set_pins(
        cfg.get("_UC_IO_RADIO_ON"),
        cfg.get("_UC_IO_PWRKEY"),
        cfg.get("_UC_UART_MODEM_TX"),
        cfg.get("_UC_UART_MODEM_RX"),
    )

    cellular.enable_uart_for_internal_modem()

    is_secondary_transfer_protocol_enabled = cfg.get("ENABLE_SECONDARY_MEASUREMENT_TRANSMISSION")


def deinit():
    logging.info("Deactivate cellular: {}".format(cellular.deactivate()))
    cellular.reset_modem_instance()
    cellular.disable_uart_for_internal_modem()


def prepareForConnectAndUpload():
    modem_instance = cellular.get_modem_instance()
    if modem_instance is None:
        return

    modem_instance.reset_uart()
    modem_instance.prioritizeWWAN()


def prepareForGPS():
    modem_instance = cellular.get_modem_instance()
    if modem_instance is None:
        return
    modem_instance.prioritizeGNSS()


def updateSignalQuality(cfg, measurements):
    if not cfg.get("_MEAS_NETWORK_STAT_ENABLE"):
        return

    modem_instance = cellular.get_modem_instance()
    if modem_instance is None:
        return

    rssi = modem_instance.get_rssi()
    rsrp, rsrq = modem_instance.get_extended_signal_quality()
    mcc, mnc = modem_instance.get_registered_mcc_mnc()
    lac, ci = modem_instance.get_lac_n_cell_id()

    set_value_float(measurements, "cell_rssi", rssi, SenmlSecondaryUnits.SENML_SEC_UNIT_DECIBEL_MILLIWATT, 1)
    set_value_float(measurements, "cell_rsrp", rsrp, SenmlSecondaryUnits.SENML_SEC_UNIT_DECIBEL_MILLIWATT, 1)
    set_value_float(measurements, "cell_rsrq", rsrq, SenmlSecondaryUnits.SENML_SEC_UNIT_DECIBEL_MILLIWATT, 1)

    set_value_int(measurements, "cell_mcc", mcc)
    set_value_int(measurements, "cell_mnc", mnc)
    set_value_int(measurements, "cell_lac", lac)
    set_value_int(measurements, "cell_ci", ci)


def update_hw_ids(measurements, is_senml=True, is_json=False):
    modem_instance = cellular.get_modem_instance()
    if modem_instance is None:
        return

    imsi, iccid = modem_instance.get_sim_card_ids()

    modem_imei = modem_instance.get_modem_imei()

    if is_senml:
        set_value_int(measurements, "cell_imsi", imsi)
        set_value_int(measurements, "cell_iccid", iccid)
        set_value_int(measurements, "cell_imei", modem_imei)
    elif is_json:
        measurements["cell_imsi"] = imsi
        measurements["cell_iccid"] = iccid
        measurements["cell_imei"] = modem_imei


# network connection
def connect(cfg):
    logging.info("Connecting to cellular...")
    protocol_config = cfg.get_protocol_config()
    results = {}

    modem_instance = cellular.get_modem_instance()

    logging.debug("cellular connect modem instance is None: " + str(modem_instance is None))
    if modem_instance is None or not modem_instance.has_sim():
        return results

    status, init_duration, activation_duration, attachment_duration, _ = cellular.connect(cfg.get_cfg_module())
    set_value(results, "status", status == cellular.MODEM_CONNECTED)

    # if network statistics are enabled
    if cfg.get("_MEAS_NETWORK_STAT_ENABLE"):
        set_value(results, "cell_init_duration", init_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
        set_value(results, "cell_act_duration", activation_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
        set_value(results, "cell_att_duration", attachment_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)

    connection_duration = -1
    sec_connection_duration = -1

    if status == cellular.MODEM_CONNECTED:
        global transfer_client
        global transfer_secondary_client

        from . import transfer_protocol

        connection_start_ms = ticks_ms()

        # AT command based implementation of communication of Quectel BG600L
        modem_model = modem_instance.get_model()
        if modem_model and "bg600" in modem_model:
            transfer_client = transfer_protocol.TransferProtocolModemAT(cfg, modem_instance)
            transfer_client.protocol_config.client_name = "{}_ca".format(cfg.get("device_id"))

            if is_secondary_transfer_protocol_enabled:
                transfer_secondary_client = transfer_protocol.TransferProtocolModemAT(cfg, modem_instance, True)
                transfer_secondary_client.protocol_config.client_name = "{}_ca".format(cfg.get("device_id"))
                logging.info("Secondary protocol enabled for modem AT transfer protocol")
        elif cfg.protocol == "coap":
            transfer_client = transfer_protocol.TransferProtocolCoAP(cfg)
            transfer_client.protocol_config.client_name = "{}_cc".format(cfg.get("device_id"))
        elif cfg.protocol == "mqtt":
            transfer_client = transfer_protocol.TransferProtocolMQTT(cfg)
            transfer_client.protocol_config.client_name = "{}_cm".format(cfg.get("device_id"))
        else:
            transfer_client = None

        tc_success = transfer_client.connect()
        connection_duration = ticks_diff(ticks_ms(), connection_start_ms)

        tc_secondary_success = False
        if is_secondary_transfer_protocol_enabled:
            sec_connection_start_ms = ticks_ms()
            tc_secondary_success = transfer_secondary_client.connect()
            sec_connection_duration = ticks_diff(ticks_ms(), sec_connection_start_ms)

        if modem_model and "bg600" in modem_model:
            logging.debug("tc_success: {}".format(tc_success))
            set_value(
                results,
                "status",
                status == cellular.MODEM_CONNECTED and tc_success,
            )

            if is_secondary_transfer_protocol_enabled:
                logging.debug("tc_secondary_success: {}".format(tc_secondary_success))
                set_value(
                    results,
                    "secondary_conn_status",
                    1 if tc_secondary_success else 0,
                )

        _, valid = system_time()
        logging.info("system time valid: {}".format(valid))
        if tc_success and not valid:
            # if system time is invalid, try to update it from network time
            cellular.update_rtc_from_network_time(modem_instance, True)

    cell_duration = 0
    if init_duration >= 0:
        cell_duration += init_duration
    if activation_duration >= 0:
        cell_duration += activation_duration
    if attachment_duration >= 0:
        cell_duration += attachment_duration
    if connection_duration >= 0:
        cell_duration += connection_duration

    set_value(results, "cell_duration", cell_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
    set_value(results, "cell_con_duration", connection_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
    if sec_connection_duration >= 0:
        set_value(results, "sec_cell_con_duration", sec_connection_duration, SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)

    return results


def is_connected():
    modem_instance = cellular.get_modem_instance()
    return (
        modem_instance
        and transfer_client
        and modem_instance.is_connected()
        and (
            transfer_client.is_connected()
            or (is_secondary_transfer_protocol_enabled and transfer_secondary_client and transfer_secondary_client.is_connected())
        )
    )


def coord_to_double(part1, part2, part3):
    try:
        direction = {"N": 1, "S": -1, "E": 1, "W": -1}
        return (int(part1) + float(part2) / 60.0) * direction[part3]
    except Exception as e:
        logging.exception(e, "error converting coord {} {} {}".format(part1, part2, part3))
        return None


def prepare_gps_assistance(cfg, modem_instance):
    try:
        if not modem_instance.prioritizeWWAN():
            return False
        disconnect()
        if not modem_instance.configure_gps_xtra():
            return False
        if not modem_instance.prioritizeWWAN():
            return False

        status, _, _, _, _ = cellular.connect(cfg.get_cfg_module())
        if status != cellular.MODEM_CONNECTED:
            logging.error("Cellular registration/attachment failed for XTRA")
            return False
        if not modem_instance.prioritizeWWAN():
            return False
        # The modem-managed XTRA downloader uses its own APN, not the MQTT/CoAP context.
        return modem_instance.prepare_gps_xtra(cfg.get("_APN"), cfg.get("_IP_VERSION"))
    except (OSError, ValueError) as e:
        logging.exception(e, "GPS assistance preparation failed")
        return False
    finally:
        modem_instance.prioritizeGNSS()


def get_gps_position(cfg, measurements, keep_open=False):
    total_start_time = ticks_ms()
    modem_instance = cellular.get_modem_instance()
    if modem_instance is None:
        return False

    status = False
    xtra_enabled = cfg.get("_MEAS_GPS_XTRA_ENABLE") and cfg.get("network") == "cellular"

    if not modem_instance.is_gps_on():
        if xtra_enabled:
            assistance_start = ticks_ms()
            if hasattr(modem_instance, "configure_gps_xtra"):
                assistance_ready = prepare_gps_assistance(cfg, modem_instance)
            else:
                logging.error("GPS XTRA is not supported by this modem")
                assistance_ready = False
            set_value(measurements, "gps_xtra_ready", assistance_ready)
            set_value(
                measurements, "gps_xtra_dur", ticks_diff(ticks_ms(), assistance_start), SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND
            )
            if not assistance_ready:
                logging.warning("XTRA unavailable; continuing with ordinary GNSS")
        for i in range(0, 10):
            if modem_instance.set_gps_state(True):
                break
            modem_instance.set_gps_state(False)
            sleep_ms(500)

    if modem_instance.is_gps_on():
        start_time = ticks_ms()

        timeout_ms = 120000
        min_satellite_fix_num = 4
        if cfg.has("_MEAS_GPS_TIMEOUT"):
            timeout_ms = cfg.get("_MEAS_GPS_TIMEOUT") * 1000

        if cfg.has("_MEAS_GPS_SATELLITE_FIX_NUM"):
            min_satellite_fix_num = cfg.get("_MEAS_GPS_SATELLITE_FIX_NUM")

        _, lat, lon, num_of_sat, hdop = modem_instance.get_gps_position(timeout_ms, min_satellite_fix_num)
        set_value(measurements, "gps_dur", ticks_diff(ticks_ms(), start_time), SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
        if lat is not None and lon is not None:
            latD = coord_to_double(lat[0], lat[1], lat[2])
            lonD = coord_to_double(lon[0], lon[1], lon[2])
            set_value(measurements, "gps_lat", latD, SenmlUnits.SENML_UNIT_DEGREES_LATITUDE)
            set_value(measurements, "gps_lon", lonD, SenmlUnits.SENML_UNIT_DEGREES_LONGITUDE)
            set_value(measurements, "gps_num_of_sat", num_of_sat)
            set_value(measurements, "gps_hdop", hdop)
            status = True
    if not keep_open:
        modem_instance.set_gps_state(False)
    if xtra_enabled:
        set_value(measurements, "gps_total_dur", ticks_diff(ticks_ms(), total_start_time), SenmlSecondaryUnits.SENML_SEC_UNIT_MILLISECOND)
    return status


def create_message_senml(device_id, measurements):
    message = SenmlPackJson((device_id + "-") if device_id is not None else None)

    if "dt" in measurements:
        message.base_time = measurements["dt"]["value"]

    for key in measurements:
        if isinstance(measurements[key], dict):
            if "unit" in measurements[key]:
                message.add(SenmlRecord(key, unit=measurements[key]["unit"], value=measurements[key]["value"]))
            elif key != "dt":
                message.add(SenmlRecord(key, value=measurements[key]["value"]))
        elif measurements[key] is not None:
            message.add(SenmlRecord(key, value=measurements[key]))

    return message.to_json()


def create_message_json_with_units(device_id, measurements):
    import ujson

    return ujson.dumps(measurements)


def create_message_json_without_units(device_id, measurements):
    import ujson

    message = {}
    for key in measurements:
        if isinstance(measurements[key], dict) and "value" in measurements[key]:
            message[key] = measurements[key]["value"]
        elif measurements[key] is not None:
            message[key] = measurements[key]
    return ujson.dumps(message)


def create_message(device_id, measurements):
    return create_message_senml(device_id, measurements)


def create_secondary_message(device_id, measurements):
    if not is_secondary_transfer_protocol_enabled:
        logging.warning("Secondary message creation requested but secondary transfer protocol is not enabled")
        return None

    if not transfer_secondary_client:
        logging.warning("Secondary message creation requested but secondary transfer client is not initialized")
        return None

    format = "senml"
    if transfer_secondary_client._secondary_protocol_info and "format" in transfer_secondary_client._secondary_protocol_info:
        format = transfer_secondary_client._secondary_protocol_info.get("format")

    if format == "json_without_units":
        return create_message_json_without_units(device_id, measurements)
    elif format == "json_with_units":
        return create_message_json_with_units(device_id, measurements)
    elif format == "senml":
        return create_message_senml(device_id, measurements)

    return None


def send_message(cfg, message, explicit_channel_name=None):
    if transfer_client is not None:
        return transfer_client.send_packet(message, explicit_channel_name)
    return False


def send_secondary_message(cfg, message, explicit_channel_name=None):
    explicit_channel_name = (
        "/{}".format(cfg.get("device_id"))
        if transfer_secondary_client and transfer_secondary_client._secondary_protocol_info.get("append_mac_to_topic")
        else None
    )

    if transfer_secondary_client is not None:
        return transfer_secondary_client.send_packet(message, explicit_channel_name)
    return False


def send_control_message(cfg, message, configSubtopic):
    if transfer_client is not None:
        return transfer_client.send_control_packet(message, configSubtopic)
    return False


def send_config_message(cfg, message, code):
    if transfer_client is not None:
        return transfer_client.send_control_packet(
            '[{"n":"config","vs":"' + message + '"}, { "n": "e", "v": ' + str(code) + " }]",
            "/configResponse",
        )
    return False


def disconnect():
    global transfer_client
    if transfer_client is not None:
        transfer_client.disconnect()
        transfer_client = None

    global transfer_secondary_client
    if transfer_secondary_client is not None:
        transfer_secondary_client.disconnect()
        transfer_secondary_client = None


def deactivate():
    cellular.deactivate()
    cellular.disable_uart_for_internal_modem()
    cellular.reset_modem_instance()


def check_and_apply_ota(cfg):
    if transfer_client is not None:
        from . import ota

        ota.checkAndApply(transfer_client)

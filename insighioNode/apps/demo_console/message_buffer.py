import logging

from . import cfg
import json
import utils
import utime
import _thread

storage_file_name = "measurements.log"
CURRENT_MEAS_TEMP = "measurement.current"
MAX_NUMBER_OF_FORCED_MESSAGES = 1000

message_buffer_size = cfg.get("_BATCH_UPLOAD_MESSAGE_BUFFER")

mutex = _thread.allocate_lock()

from device_info.rtc import system_time, _ESP32_SYS_TIME_OFFSET


def buffered_measurements_count():
    return utils.countFlagFileLines(storage_file_name) + utils.countFlagFileLines(CURRENT_MEAS_TEMP)


def calculate_MAX_NUMBER_OF_FORCED_MESSAGES():
    global MAX_NUMBER_OF_FORCED_MESSAGES
    current_message_count = buffered_measurements_count()
    file_size = utils.getFlagFileSize(storage_file_name)
    logging.debug("Current file size: {}".format(file_size))

    if current_message_count == 0:
        MAX_NUMBER_OF_FORCED_MESSAGES = 1000
    else:
        average_message_size = file_size // current_message_count if current_message_count > 0 else 0
        MAX_NUMBER_OF_FORCED_MESSAGES = utils.getFreeSpace() // average_message_size if average_message_size > 0 else 1000
        MAX_NUMBER_OF_FORCED_MESSAGES -= 1
        logging.debug("Updated MAX_NUMBER_OF_FORCED_MESSAGES to {}".format(MAX_NUMBER_OF_FORCED_MESSAGES))


def timestamp_measurements(measurements, round_seconds=False):
    epoch, valid = system_time()

    # Friday, April 15, 2022
    if valid:
        measurements["dt"] = {"value": epoch - (epoch % 60 if round_seconds else 0)}  # time offset 1970 -> 2000
    else:
        measurements["diff_dt"] = {"value": utime.time()}


def update_timestamp_based_on_diff_dt(measurements, round_seconds=False):
    epoch, valid = system_time()

    # Friday, April 15, 2022
    if "diff_dt" in measurements and "dt" not in measurements:
        if valid:
            # get time jump offset (seconds)
            epoch_diff = utils.readFromFlagFile("/epoch_diff")
            try:
                epoch_diff = int(epoch_diff)
            except:
                epoch_diff = 0

            # need to ensure that epoch_diff is always correct!
            measurement_timestamp = _ESP32_SYS_TIME_OFFSET + epoch_diff + measurements["diff_dt"]["value"]
            measurements["dt"] = {
                "value": measurement_timestamp - (measurement_timestamp % 60 if round_seconds else 0)
            }  # time offset 1970 -> 2000

        measurements["time_diff"] = {"value": measurements["diff_dt"]["value"]}

        del measurements["diff_dt"]


def store_measurement(measurements, force_store=False):
    global mutex
    number_of_measurements = buffered_measurements_count()
    logging.info("Message #" + str(number_of_measurements))

    # if number_of_measurements > 10:
    calculate_MAX_NUMBER_OF_FORCED_MESSAGES()

    if (
        message_buffer_size
        and number_of_measurements < message_buffer_size
        or (force_store and number_of_measurements < MAX_NUMBER_OF_FORCED_MESSAGES)
    ):
        data = json.dumps(measurements) + "\n"
        with mutex:
            utils.appendToFlagFile(storage_file_name, data)
            return True
    return False


def keep_temp_measurement(measurements):
    try:
        data = json.dumps(measurements) + "\n"
        with mutex:
            utils.writeToFlagFile(CURRENT_MEAS_TEMP, data)
            return True
    except Exception as e:
        logging.exception(e, "Exception while storing temporary measurement:")
        return False


def read_temp_measurement():
    try:
        with mutex:
            data = utils.readFromFlagFile(CURRENT_MEAS_TEMP)
        if data:
            return json.loads(data)
        return None
    except Exception as e:
        logging.exception(e, "Exception while reading temporary measurement:")
        return None


def move_temp_measurement_to_storage():
    try:
        with mutex:
            data = utils.readFromFlagFile(CURRENT_MEAS_TEMP)
            if data:
                utils.appendToFlagFile(storage_file_name, data)
                utils.deleteFlagFile(CURRENT_MEAS_TEMP)
                return True
        return False
    except Exception as e:
        logging.exception(e, "Exception while moving temporary measurement to storage:")
        return False


def parse_stored_measurements_and_upload(network, current_measurement):
    """Stream upload snapshots, retaining unprocessed records after an interruption."""
    global mutex
    import device_info

    error_file = storage_file_name + ".err"
    upload_file_name = storage_file_name + ".up"
    with mutex:
        # Never overwrite a snapshot left behind by an interrupted upload.
        if not utils.existsFlagFile(upload_file_name) and utils.existsFlagFile(storage_file_name):
            if not utils.renameFlagFile(storage_file_name, upload_file_name):
                return False
        elif utils.existsFlagFile(upload_file_name) and utils.existsFlagFile(storage_file_name):
            logging.info("Resuming interrupted upload; active measurements kept for the next upload")

    if not utils.existsFlagFile(upload_file_name) and not utils.existsFlagFile(storage_file_name + ".up"):
        return

    completed_without_errors = True

    for source in (upload_file_name, storage_file_name):
        if not utils.existsFlagFile(source):
            continue

        logging.info("stored measurements found, about to upload: " + source)
        try:
            with open(utils.decorateFlagPath(source), "r") as stored_measurements:
                for line in stored_measurements:
                    utime.sleep_ms(50)
                    device_info.wdt_reset()
                    line = line.rstrip("\r\n")
                    if not line:
                        continue

                    keep_message = False
                    try:
                        data = json.loads(line)
                        # if "dt" in data and data["dt"]["value"] == current_measurement["dt"]["value"]:
                        #     data = current_measurement.copy()
                        # data holds the measurement to be uploaded. if current_measurement is a superset of it, use current_measurement instead
                        # if all(k in current_measurement and current_measurement[k] == v for k, v in data.items()):
                        #     data = current_measurement.copy()
                        #     logging.debug("Using current measurement as it is a superset of stored data")

                        update_timestamp_based_on_diff_dt(data, True)

                        if utils.get_var_from_module(network, "is_secondary_transfer_protocol_enabled"):
                            message_sec = network.create_secondary_message(cfg.get("device_id"), data)
                            message_sec_send_status = network.send_secondary_message(cfg, message_sec)
                            logging.debug("Secondary message send status: " + str(message_sec_send_status))
                            data["secondary_message_send_status"] = {"value": 1 if message_sec_send_status else 0}
                            completed_without_errors &= message_sec_send_status
                            logging.debug("Secondary Message send status: {}".format(message_sec_send_status))

                        message = network.create_message(cfg.get("device_id"), data)
                        message_send_status = network.send_message(cfg, message)

                        completed_without_errors &= message_send_status

                        logging.debug("Message send status: {}".format(message_send_status))

                        # Preserve the existing handling of unconfirmed modem transmissions.
                        keep_message = not completed_without_errors
                    except Exception as e:
                        logging.exception(e, "error reading line: [{}]".format(line))
                        completed_without_errors = False
                        keep_message = True

                    if keep_message:
                        logging.info("Failed message appended for future upload: " + line)
                        with mutex:
                            if not utils.appendToFlagFile(error_file, line + "\n"):
                                logging.error("Unable to retain failed measurement")

            with mutex:
                utils.deleteFlagFile(source)
        except Exception as e:
            logging.exception(e, "error processing stored measurements: [{}]".format(source))

    # Attempt to delete the error file if all messages were successfully processed.
    if completed_without_errors:
        with mutex:
            if utils.existsFlagFile(error_file):
                utils.deleteFlagFile(error_file)
    else:
        with mutex:
            if utils.existsFlagFile(error_file):
                utils.renameFlagFile(error_file, storage_file_name)
                logging.info("Retaining measurement file.")

    return completed_without_errors

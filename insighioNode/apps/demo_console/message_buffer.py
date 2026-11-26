import logging

from . import cfg
import json
import uos
import utils
import utime
import _thread

storage_file_name = "measurements.log"
queue_dir = "measurements.queue"
message_buffer_size = cfg.get("_BATCH_UPLOAD_MESSAGE_BUFFER")
mutex = _thread.allocate_lock()

from device_info.rtc import system_time, _ESP32_SYS_TIME_OFFSET


def _queue_path(name=""):
    return utils.decorateFlagPath(queue_dir + ("/" + name if name else ""))


def _queue_files():
    try:
        return uos.listdir(_queue_path())
    except OSError as e:
        if e.args and e.args[0] == 2:
            return []
        raise


def _record_ids(files):
    return sorted({name.split(".")[0] for name in files if name.endswith(".msg") or name.endswith(".updated")})


def _recover_temporary_records(files):
    for name in files:
        if not name.endswith(".tmp") or not name[:-4].isdigit():
            continue
        record_id = name[:-4]
        temporary = _queue_path(name)
        try:
            with open(temporary, "r") as source:
                data = json.load(source)
            if not isinstance(data, dict):
                raise ValueError("Measurement is not an object")
        except ValueError as e:
            logging.exception(e, "Removing incomplete measurement [{}]".format(record_id))
            uos.remove(temporary)
            continue

        updated = _queue_path(record_id + ".updated")
        if utils.existsFile(updated):
            uos.remove(temporary)
        else:
            suffix = ".updated" if utils.existsFile(_queue_path(record_id + ".msg")) else ".msg"
            uos.rename(temporary, _queue_path(record_id + suffix))
            logging.info("Recovered interrupted measurement [{}]".format(record_id))
    return _queue_files()


def _legacy_count(name):
    path = utils.decorateFlagPath(name)
    try:
        with open(path, "r") as source:
            return sum(1 for line in source if line.strip())
    except OSError as e:
        if e.args and e.args[0] == 2:
            return 0
        raise


def buffered_measurements_count():
    with mutex:
        return (
            len(_record_ids(_recover_temporary_records(_queue_files())))
            + _legacy_count(storage_file_name)
            + _legacy_count(storage_file_name + ".up")
        )


def timestamp_measurements(measurements, round_seconds=False):
    epoch, valid = system_time()

    if valid:
        measurements["dt"] = {"value": epoch - (epoch % 60 if round_seconds else 0)}
    else:
        measurements["diff_dt"] = {"value": utime.time()}


def update_timestamp_based_on_diff_dt(measurements, round_seconds=False):
    epoch, valid = system_time()

    if "diff_dt" in measurements and "dt" not in measurements:
        if valid:
            epoch_diff = utils.readFromFlagFile("/epoch_diff")
            try:
                epoch_diff = int(epoch_diff)
            except:
                epoch_diff = 0

            measurement_timestamp = _ESP32_SYS_TIME_OFFSET + epoch_diff + measurements["diff_dt"]["value"]
            measurements["dt"] = {
                "value": measurement_timestamp - (measurement_timestamp % 60 if round_seconds else 0)
            }

        measurements["time_diff"] = {"value": measurements["diff_dt"]["value"]}
        del measurements["diff_dt"]


def _write_record(record_id, suffix, measurements):
    temporary = _queue_path(record_id + ".tmp")
    destination = _queue_path(record_id + suffix)
    try:
        data = json.dumps(measurements).encode("utf-8")
        with open(temporary, "wb") as target:
            if target.write(data) != len(data):
                raise OSError("Incomplete measurement write")
        uos.rename(temporary, destination)
        return True
    except Exception as e:
        logging.exception(e, "Error storing measurement [{}]".format(record_id))
        try:
            uos.remove(temporary)
        except OSError as cleanup_error:
            if not cleanup_error.args or cleanup_error.args[0] != 2:
                logging.exception(cleanup_error, "Error removing incomplete measurement")
        return False


def store_measurement_with_handle(measurements, force_store=False):
    try:
        with mutex:
            files = _recover_temporary_records(_queue_files())
            count = len(_record_ids(files)) + _legacy_count(storage_file_name) + _legacy_count(storage_file_name + ".up")
            logging.info("Message #{}".format(count))
            if not force_store and (not message_buffer_size or count >= message_buffer_size):
                logging.error("Measurement buffer is full or disabled")
                return None

            try:
                uos.mkdir(_queue_path())
            except OSError as e:
                if not e.args or e.args[0] != 17:
                    raise

            ids = [int(name.split(".")[0]) for name in files if name.split(".")[0].isdigit()]
            record_id = "{:010d}".format(max(ids) + 1 if ids else 0)
            return record_id if _write_record(record_id, ".msg", measurements) else None
    except Exception as e:
        logging.exception(e, "Unable to store measurement")
        return None


def store_measurement(measurements, force_store=False):
    return store_measurement_with_handle(measurements, force_store) is not None


def update_stored_measurement(record_id, measurements):
    if record_id is None:
        return False
    with mutex:
        if not utils.existsFile(_queue_path(record_id + ".msg")):
            logging.error("Measurement [{}] no longer exists".format(record_id))
            return False
        return _write_record(record_id, ".updated", measurements)


def upload_measurement(network, data):
    try:
        update_timestamp_based_on_diff_dt(data, True)
        if utils.get_var_from_module(network, "is_secondary_transfer_protocol_enabled"):
            try:
                message = network.create_secondary_message(cfg.get("device_id"), data)
                secondary_status = bool(network.send_secondary_message(cfg, message))
            except Exception as e:
                logging.exception(e, "Secondary measurement upload failed")
                secondary_status = False
            data["secondary_message_send_status"] = {"value": 1 if secondary_status else 0}

        message = network.create_message(cfg.get("device_id"), data)
        status = network.send_message(cfg, message)
        if status is not True:
            logging.error("Measurement upload was not acknowledged")
            return False
        return True
    except Exception as e:
        logging.exception(e, "Measurement upload failed")
        return False


def _upload_legacy_file(network, name):
    import device_info

    path = utils.decorateFlagPath(name)
    if not utils.existsFile(path):
        return True
    try:
        with open(path, "r") as source:
            for line in source:
                if not line.strip():
                    continue
                device_info.wdt_reset()
                utime.sleep_ms(50)
                if not upload_measurement(network, json.loads(line)):
                    return False
        if not utils.deleteFile(path):
            return False
        return True
    except Exception as e:
        logging.exception(e, "Error uploading legacy measurements [{}]".format(name))
        return False


def _upload_record(network, record_id):
    import device_info

    original = _queue_path(record_id + ".msg")
    updated = _queue_path(record_id + ".updated")
    try:
        with mutex:
            path = updated if utils.existsFile(updated) else original
            with open(path, "r") as source:
                data = json.load(source)
        device_info.wdt_reset()
        utime.sleep_ms(50)
        if not upload_measurement(network, data):
            return False
        with mutex:
            if utils.existsFile(original) and not utils.deleteFile(original):
                return False
            if utils.existsFile(updated) and not utils.deleteFile(updated):
                return False
        return True
    except Exception as e:
        logging.exception(e, "Error uploading measurement [{}]".format(record_id))
        return False


def parse_stored_measurements_and_upload(network):
    with mutex:
        record_ids = _record_ids(_recover_temporary_records(_queue_files()))

    completed_without_errors = True
    for name in (storage_file_name + ".up", storage_file_name):
        if not _upload_legacy_file(network, name):
            completed_without_errors = False

    for record_id in record_ids:
        if not _upload_record(network, record_id):
            completed_without_errors = False

    return completed_without_errors

import logging
from . import cfg

from utils import locked_measurements

_name_mapping = cfg.get("_MEAS_NAME_EXT_MAPPING")

# fallback for backward compatibility
if _name_mapping is None and cfg.has("_MEAS_NAME_MAPPING"):
    _name_mapping = cfg.get("_MEAS_NAME_MAPPING")
    _name_mapping_extended = {}
    if _name_mapping is not None:
        for key, value in _name_mapping.items():
            _name_mapping_extended[key] = {"alias": value, "unit": None}
    _name_mapping = _name_mapping_extended


def get_meas_name(or_name):
    if cfg.is_temp():
        return or_name

    if _name_mapping is None or or_name not in _name_mapping or "alias" not in _name_mapping[or_name]:
        return or_name
    try:
        return _name_mapping[or_name]["alias"]
    except:
        return or_name


def get_meas_unit(or_name, or_unit):
    if cfg.is_temp():
        return or_unit

    if _name_mapping is None or or_name not in _name_mapping or "unit" not in _name_mapping[or_name]:
        return or_unit
    try:
        return _name_mapping[or_name]["unit"]
    except:
        return or_unit


def set_value(measurements, key, value, unit=None):
    if value is not None:
        record = {"value": value}
        custom_unit = get_meas_unit(key, unit)
        if custom_unit is not None:
            record["unit"] = custom_unit
        measurements[get_meas_name(key)] = record
        return True
    return False


def add_locked_measurements(measurements):
    if cfg.is_temp() or cfg.get("network") not in ("wifi", "cellular"):
        return

    if not cfg.get("_MEAS_LOCKED"):
        locked_measurements.delete_content()
        return

    locked = None
    try:
        locked = locked_measurements.load()
    except (OSError, ValueError) as e:
        logging.error("Unable to load locked measurements: {}".format(e))
        return

    if locked is None:
        _update_locked_measurements(measurements)
        return

    for name, unit in locked.items():
        if get_meas_name(name) not in measurements:
            set_value(measurements, name, "err", unit or None)


def _update_locked_measurements(measurements):
    logging.debug("About to update locked values")

    # generate a dictionary that as key has the measurement name and as value has the record's unit
    meas_units = {}
    for name, record in measurements.items():
        measurement_name = get_meas_name(name)
        if "unit" in record:
            meas_units[measurement_name] = record["unit"]
        else:
            meas_units[measurement_name] = ""

    import json

    locked_measurements.write_content(json.dumps(meas_units))


def set_value_int(measurements, key, value, unit=None):
    if value is not None:
        try:
            set_value(measurements, key, round(float(value)), unit)
        except Exception as e:
            logging.exception(e, "set_value_int error: [{}]".format(value))
            return False
        return True
    return None


def set_value_float(measurements, key, value, unit=None, precision=3, multiplier=1):
    if value is not None:
        if isinstance(value, str):
            try:
                value = float(value) * multiplier
            except Exception as e:
                logging.exception(e, "set_value_float error: [{}]".format(value))
                return False
        elif isinstance(value, int) or isinstance(value, float):
            value = value * multiplier

        try:
            value = round(value, precision)

            set_value(
                measurements,
                key,
                value,
                unit,
            )
        except Exception as e:
            logging.exception(e, "set_value_float error: [{}]".format(value))

        return True
    return None


def _has(obj, key):
    if not obj or not key:
        return False
    try:
        return key in obj
    except:
        return False


def _get(obj, key):
    if not obj or not key:
        return None
    try:
        return obj[key]
    except:
        return None

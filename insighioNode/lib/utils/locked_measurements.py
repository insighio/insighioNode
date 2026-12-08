import json
import logging

import utils

FLAG_FILE = "/locked_measurements.json"
TEMP_FILE = FLAG_FILE + ".tmp"


def validate(snapshot):
    if not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("Locked measurements must be a non-empty object")
    for name, unit in snapshot.items():
        if not isinstance(name, str) or not name or not isinstance(unit, str):
            raise ValueError("Invalid locked measurement name or unit")
    return snapshot


def load():
    if not utils.existsFlagFile(FLAG_FILE):
        raise OSError("Locked measurements file is missing")
    return validate(json.loads(utils.readFromFlagFile(FLAG_FILE)))


def write_content(content):
    if not utils.writeToFlagFile(TEMP_FILE, content):
        raise OSError("Unable to write locked measurements")
    if not utils.renameFlagFile(TEMP_FILE, FLAG_FILE):
        raise OSError("Unable to replace locked measurements")


def delete_content():
    if utils.existsFlagFile(FLAG_FILE):
        utils.deleteFlagFile(FLAG_FILE)


def save(snapshot):
    validate(snapshot)
    if utils.existsFlagFile(FLAG_FILE):
        try:
            if load() == snapshot:
                return False
        except ValueError as e:
            logging.error("Replacing invalid locked measurements: {}".format(e))
    write_content(json.dumps(snapshot))
    return True

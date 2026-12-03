import logging
import esp32
import uos

key_value_storage = esp32.NVS("insighio")

_DATA_DIR = "/data"
_CHUNK_SIZE = 4096  # 4KB chunks for file operations


def list_files_recursive(folder):
    files = []
    for entry in uos.ilistdir(folder):
        name = entry[0]
        path = folder + "/" + name
        if entry[1] == 0x4000:  # directory
            files += list_files_recursive(path)
        else:
            files.append(path)
    return files


def existsFile(source):
    try:
        logging.debug("existsFile: " + source)
        uos.stat(source)
        return True
    except Exception as e:
        return False


_USE_DATA_DIR = existsFile("/data")


def update_USE_DATA_DIR():
    global _USE_DATA_DIR
    _USE_DATA_DIR = existsFile("/data")
    if not _USE_DATA_DIR:
        logging.debug("No /data directory found. Using root directory.")
    else:
        logging.debug("Using /data directory.")


def data_partition_in_use():
    return _USE_DATA_DIR


def copyFile(source, destination):
    try:
        logging.debug("copyFile: " + source + ", " + destination)
        with open(source, "rb") as in_file:
            with open(destination, "wb") as out_file:
                while True:
                    chunk = in_file.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    out_file.write(chunk)
        return True
    except Exception as e:
        logging.exception(e, "Error copying file [{}] to [{}]".format(source, destination))
        return False


def renameFile(source, destination):
    try:
        logging.debug("renameFile: " + source + ", " + destination)
        uos.rename(source, destination)
        return True
    except Exception as e:
        logging.exception(e, "Error renaming file [{}] to [{}]".format(source, destination))
        return False


def readFromFile(source, chunked=False):
    try:
        logging.debug("readFromFile: " + source)
        if chunked:
            # Return a generator for large files
            def chunk_generator():
                with open(source, "rb") as f:
                    while True:
                        chunk = f.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        yield chunk

            return chunk_generator()
        else:
            # Return the entire file contents as a string
            with open(source, "r") as f:
                contents = f.read()
            return contents
    except Exception as e:
        logging.exception(e, "Error reading file [{}]".format(source))
        return "" if not chunked else iter([])


def appendToFile(destination, content):
    logging.debug("appendToFile: " + destination)
    return writeToFile(destination, content, True)


def writeToFile(destination, content, do_append=False):
    try:
        logging.debug("writeToFile: " + destination)
        with open(destination, "w" if not do_append else "a") as file:
            file.write(content)
        return True
    except Exception as e:
        logging.exception(e, "Error writing to file [{}]".format(destination))
        return False


def deleteFile(destination):
    try:
        logging.debug("deleteFile: " + destination)
        uos.remove(destination)
        return True
    except Exception as e:
        logging.exception(e, "Error deleting file [{}]".format(destination))
        return False


def countFileLines(source):
    lines = 0
    try:
        logging.debug("countFileLines: " + source)
        with open(source, "r") as f:
            for line in f:
                lines += 1
    except Exception as e:
        logging.exception(e, "Error counting lines in file [{}]".format(source))

    return lines


def getFileSize(source):
    try:
        import uos

        return uos.stat(source)[6]
    except:
        return 0


############ Auxilary file system functions


def decorateFlagPath(path):
    if _USE_DATA_DIR:
        path = _DATA_DIR + ("" if path.startswith("/") else "/") + path
    return path


def existsFlagFile(source):
    source = decorateFlagPath(source)
    return existsFile(source)


def copyFlagFile(source, destination):
    source = decorateFlagPath(source)
    destination = decorateFlagPath(destination)
    return copyFile(source, destination)


def renameFlagFile(source, destination):
    source = decorateFlagPath(source)
    destination = decorateFlagPath(destination)
    return renameFile(source, destination)


def readFromFlagFile(source):
    source = decorateFlagPath(source)
    return readFromFile(source)


def appendToFlagFile(destination, content):
    destination = decorateFlagPath(destination)
    return appendToFile(destination, content)


def writeToFlagFile(destination, content):
    destination = decorateFlagPath(destination)
    return writeToFile(destination, content, False)


def deleteFlagFile(destination):
    destination = decorateFlagPath(destination)
    return deleteFile(destination)


def countFlagFileLines(destination):
    destination = decorateFlagPath(destination)
    return countFileLines(destination)


def getFlagFileSize(source):
    source = decorateFlagPath(source)
    return getFileSize(source)


#########################################################3


# key max length: 15 chars
def getKeyValueInteger(key):
    try:
        return key_value_storage.get_i32(key)
    except:
        return None


def saveKeyValueInteger(key, value):
    current_value = getKeyValueInteger(key)
    if current_value != value:
        logging.debug("key-value storage: saving [{}]={}".format(key, value))
        try:
            key_value_storage.set_i32(key, value)
            key_value_storage.commit()
        except Exception as e:
            logging.exception(e, "Error saving key-value [{}]={}".format(key, value))


def eraseKeyValue(key):
    try:
        key_value_storage.erase_key(key)
    except Exception as e:
        logging.debug("Key [{}] not set".format(key))


def clearCachedStates():
    eraseKeyValue("tz_sec_offset")
    ULP_TIMESTAMP_FLAG_FILE = "/pcnt_last_read_timestamp"
    deleteFlagFile(ULP_TIMESTAMP_FLAG_FILE)


def requestFileSystemOptimization():
    deleteFile("/perfOk")


def deleteModule(module_name):
    try:
        import gc

        logging.debug(gc.mem_free())
        import sys

        del sys.modules[module_name]
        del module_name
        logging.debug(gc.mem_free())
        gc.collect()
    except Exception as e:
        logging.exception(e, "===")


def get_var_from_module(module, key):
    return getattr(module, key) if hasattr(module, key) else None


def importAndExecute(file_path):
    with open(file_path, "r") as source:
        code = source.read()
    namespace = {"__name__": "__config_validation__", "__file__": file_path}
    exec(code, namespace)
    return namespace


def getFreeSpace(root_path="/"):
    f_bsize, _, _, f_bfree, _, _, _, _, _, _ = uos.statvfs(root_path)
    return f_bsize * f_bfree

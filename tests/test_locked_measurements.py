import binascii
import ast
import importlib.util
import json
import logging
import pathlib
import re
import sys
import types

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "insighioNode/apps/demo_console"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def locked_runtime(monkeypatch, tmp_path):
    package = types.ModuleType("locked_test")
    package.__path__ = [str(APP)]
    cfg = types.ModuleType("locked_test.cfg")
    settings = {
        "network": "wifi",
        "_MEAS_NAME_EXT_MAPPING": {"temp": {"alias": "temperature", "unit": "F"}},
        "_MEAS_LOCKED": True,
    }
    cfg.get = settings.get
    cfg.has = lambda key: key in settings
    cfg.is_temp = lambda: False
    package.cfg = cfg
    monkeypatch.setitem(sys.modules, "locked_test", package)
    monkeypatch.setitem(sys.modules, "locked_test.cfg", cfg)

    external = types.ModuleType("external")
    external.__path__ = [str(ROOT / "lib-external/senml-micropython-library")]
    networking = types.ModuleType("networking")
    networking.__path__ = []
    networking.wifi = types.ModuleType("networking.wifi")
    networking.cellular = types.ModuleType("networking.cellular")
    utime = types.ModuleType("utime")
    utime.sleep_ms = utime.ticks_ms = utime.ticks_diff = lambda *args: 0
    device_info = types.ModuleType("device_info")
    device_info.__path__ = []
    rtc = types.ModuleType("device_info.rtc")
    rtc.system_time = lambda: (0, True)
    utils = types.ModuleType("utils")
    utils.__path__ = [str(ROOT / "insighioNode/lib/utils")]
    utils.decorateFlagPath = lambda name: str(tmp_path / name.lstrip("/"))
    utils.existsFlagFile = lambda name: pathlib.Path(utils.decorateFlagPath(name)).exists()
    utils.readFromFlagFile = lambda name: pathlib.Path(utils.decorateFlagPath(name)).read_text()
    utils.writeToFlagFile = lambda name, content: pathlib.Path(utils.decorateFlagPath(name)).write_text(content) >= 0
    utils.renameFlagFile = lambda source, target: bool(
        pathlib.Path(utils.decorateFlagPath(source)).replace(utils.decorateFlagPath(target))
    )
    for name, module in {
        "external": external,
        "networking": networking,
        "networking.wifi": networking.wifi,
        "networking.cellular": networking.cellular,
        "utime": utime,
        "ujson": json,
        "ubinascii": binascii,
        "device_info": device_info,
        "device_info.rtc": rtc,
        "utils": utils,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    locked_file = load_module("utils.locked_measurements", ROOT / "insighioNode/lib/utils/locked_measurements.py")
    utils.locked_measurements = locked_file
    locked_file.save({"temp": "Cel", "humidity": "%RH"})
    dictionary = load_module("locked_test.dictionary_utils", APP / "dictionary_utils.py")
    wifi = load_module("locked_test.wifi", APP / "wifi.py")
    cellular = load_module("locked_test.cellular", APP / "cellular.py")
    yield settings, cfg, dictionary, wifi, cellular, locked_file
    for name in list(sys.modules):
        if name.startswith("locked_test.") or name.startswith("external.kpn_senml") or name == "utils.locked_measurements":
            sys.modules.pop(name, None)


@pytest.mark.parametrize("network", ["wifi", "cellular"])
def test_missing_locked_values_survive_buffering_and_serialize_as_senml(locked_runtime, network):
    settings, _, dictionary, wifi, cellular, _ = locked_runtime
    settings["network"] = network
    measurements = {"humidity": {"value": 0, "unit": "%RH"}, "extra": {"value": 17}}

    dictionary.add_locked_measurements(measurements)
    buffered = json.loads(json.dumps(measurements))
    payload = wifi.create_message("device", buffered) if network == "wifi" else cellular.create_message_senml("device", buffered)
    records = {record["n"]: record for record in json.loads(payload)}

    assert records["temperature"]["vs"] == "err"
    assert records["temperature"]["u"] == "F"
    assert "v" not in records["temperature"]
    assert records["humidity"]["v"] == 0
    assert records["extra"]["v"] == 17


def test_lock_disabled_for_legacy_binary_networks_and_temporary_fetch(locked_runtime):
    settings, cfg, dictionary, _, _, _ = locked_runtime
    for network in ("lora", "satellite"):
        settings["network"] = network
        measurements = {}
        dictionary.add_locked_measurements(measurements)
        assert measurements == {}
    settings["network"] = "wifi"
    cfg.is_temp = lambda: True
    measurements = {}
    dictionary.add_locked_measurements(measurements)
    assert measurements == {}


def test_unconfigured_lock_and_healthy_alias_are_unchanged(locked_runtime):
    settings, _, dictionary, _, _, _ = locked_runtime
    measurements = {"temperature": {"value": 21, "unit": "F"}}
    dictionary.add_locked_measurements(measurements)
    assert measurements["temperature"] == {"value": 21, "unit": "F"}
    assert measurements["humidity"] == {"value": "err", "unit": "%RH"}
    settings["_MEAS_LOCKED"] = None
    untouched = {"temperature": {"value": 21}}
    dictionary.add_locked_measurements(untouched)
    assert untouched == {"temperature": {"value": 21}}


@pytest.mark.parametrize("network", ["wifi", "cellular"])
@pytest.mark.parametrize("missing_value", ["-999", "None", "not available"])
def test_configured_missing_value_is_sent_as_text(locked_runtime, network, missing_value):
    settings, _, dictionary, wifi, cellular, _ = locked_runtime
    settings["network"] = network
    settings["_MEAS_LOCK_MISSING_VALUE"] = missing_value
    measurements = {"humidity": {"value": 0, "unit": "%RH"}}
    dictionary.add_locked_measurements(measurements)
    buffered = json.loads(json.dumps(measurements))
    payload = wifi.create_message("device", buffered) if network == "wifi" else cellular.create_message_senml("device", buffered)
    records = {record["n"]: record for record in json.loads(payload)}
    assert records["temperature"]["vs"] == missing_value
    assert records["temperature"]["u"] == "F"
    assert records["humidity"]["v"] == 0


def test_generated_config_contains_only_boolean(locked_runtime):
    settings, _, dictionary, _, _, _ = locked_runtime
    template = (APP / "templ/common_templ.py").read_text()
    template = template.replace("<meas-locked>", "True")
    template = re.sub(r'"?<[a-z\-0-9]+>"?', "None", template)
    config = {}
    exec(template, config)
    settings["_MEAS_LOCKED"] = config["_MEAS_LOCKED"]
    assert config["_MEAS_LOCKED"] is True
    assert "humidity" not in template
    measurements = {}
    dictionary.add_locked_measurements(measurements)
    assert measurements["temperature"] == {"value": "err", "unit": "F"}
    assert measurements["humidity"] == {"value": "err", "unit": "%RH"}


def test_error_snapshot_is_uploaded_after_sensor_recovers(locked_runtime, monkeypatch, tmp_path):
    _, _, dictionary, wifi, _, locked_file = locked_runtime
    utils = types.ModuleType("utils")
    utils.locked_measurements = locked_file
    path = lambda name: tmp_path / name
    utils.decorateFlagPath = lambda name: str(path(name))
    utils.existsFlagFile = lambda name: path(name).exists()
    utils.countFlagFileLines = lambda name: len(path(name).read_text().splitlines()) if path(name).exists() else 0
    utils.getFlagFileSize = lambda name: path(name).stat().st_size if path(name).exists() else 0
    utils.getFreeSpace = lambda: 100000
    def append(name, data):
        with path(name).open("a") as stream:
            stream.write(data)
        return True

    utils.appendToFlagFile = append
    utils.renameFlagFile = lambda source, target: (path(source).rename(path(target)) is not None)
    utils.deleteFlagFile = lambda name: (path(name).unlink() is None)
    utils.get_var_from_module = lambda module, name: getattr(module, name, None)
    monkeypatch.setitem(sys.modules, "utils", utils)
    sys.modules["device_info"].wdt_reset = lambda: None
    sys.modules["device_info.rtc"]._ESP32_SYS_TIME_OFFSET = 0
    buffer = load_module("locked_test.message_buffer", APP / "message_buffer.py")

    failed_reading = {"dt": {"value": 100}}
    dictionary.add_locked_measurements(failed_reading)
    assert buffer.store_measurement(failed_reading, True)

    payloads = []
    network = types.SimpleNamespace(
        create_message=wifi.create_message,
        send_message=lambda cfg, payload: payloads.append(json.loads(payload)) or True,
    )
    recovered = {"dt": {"value": 200}, "temperature": {"value": 22, "unit": "F"}}
    dictionary.add_locked_measurements(recovered)
    assert buffer.parse_stored_measurements_and_upload(network, recovered)
    records = {record["n"]: record for record in payloads[0]}
    assert records["temperature"]["vs"] == "err"


@pytest.fixture
def config_handler(locked_runtime, monkeypatch):
    _, _, _, _, _, locked_file = locked_runtime
    utils = sys.modules["utils"]
    files = {}
    utils.copyFile = lambda source, target: True
    utils.readFromFile = lambda name: (ROOT / "insighioNode" / name.lstrip("/")).read_text()
    utils.writeToFile = lambda name, content: files.update({name: content}) or True
    utils.importAndExecute = lambda name: compile(files[name], name, "exec")
    utils.renameFile = lambda source, target: files.update({target: files[source]}) or True
    utils.deleteFlagFile = lambda name: pathlib.Path(utils.decorateFlagPath(name)).unlink() is None
    utils.clearCachedStates = lambda: None
    utils.requestFileSystemOptimization = lambda: None
    device = sys.modules["device_info"]
    device._CONST_ESP32 = "esp32"
    device._CONST_ESP32_WROOM = "wroom"
    device._CONST_ESP32S3 = "s3"
    device.get_hw_module_version = lambda: "s3"
    apps = types.ModuleType("apps")
    apps.__path__ = []
    demo = types.ModuleType("apps.demo_console")
    demo.__path__ = []
    config = types.ModuleType("apps.demo_console.demo_config")
    apps.demo_console = demo
    demo.demo_config = config
    for name, module in {"ure": re, "apps": apps, "apps.demo_console": demo, "apps.demo_console.demo_config": config}.items():
        monkeypatch.setitem(sys.modules, name, module)
    handler = load_module("utils.configuration_handler", ROOT / "insighioNode/lib/utils/configuration_handler.py")
    handler.cfg = config
    yield handler, utils, files, locked_file
    sys.modules.pop("utils.configuration_handler", None)


def test_reconfiguration_preserves_local_snapshot_without_rewriting(config_handler, monkeypatch):
    handler, utils, files, locked_file = config_handler
    writes = []
    original_write = utils.writeToFlagFile
    monkeypatch.setattr(utils, "writeToFlagFile", lambda name, content: writes.append(name) or original_write(name, content))

    assert handler.apply_configuration({"network": "wifi", "meas-locked": "True"}, request_file_system_optimization=False)
    assert writes == []
    assert locked_file.load() == {"temp": "Cel", "humidity": "%RH"}
    generated = files[handler.config_file]
    assert "_MEAS_LOCKED=True" in generated
    assert "humidity" not in generated

    handler.cfg._MEAS_LOCKED = True
    values = handler.get_config_values(False)
    assert values["meas_locked"] == "True"
    assert all("humidity" not in str(value) for value in values.values())


@pytest.mark.parametrize("value", ["None", "null", "true", "undefined", "-999", "a'b\\c & <tag>\nnext"])
def test_missing_value_configuration_round_trip(config_handler, value):
    handler, _, files, _ = config_handler
    assert handler.apply_configuration(
        {"network": "wifi", "meas-locked": "True", "meas-lock-missing-value": value},
        request_file_system_optimization=False,
    )
    tree = ast.parse(files[handler.config_file])
    assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_MEAS_LOCK_MISSING_VALUE" for target in node.targets)
    )
    assert ast.literal_eval(assignment.value) == value
    handler.cfg._MEAS_LOCK_MISSING_VALUE = value
    assert handler.get_config_values(False)["meas_lock_missing_value"] == value
    assert handler.get_config_values(False, True)["meas-lock-missing-value"] == value


def test_missing_value_legacy_and_invalid_configuration(config_handler):
    handler, _, files, _ = config_handler
    assert handler.apply_configuration(
        {"network": "wifi", "meas-lock-missing-value": ""}, request_file_system_optimization=False
    )
    assert "_MEAS_LOCK_MISSING_VALUE='err'" in files[handler.config_file]
    assert not handler.apply_configuration(
        {"network": "wifi", "meas-lock-missing-value": "  "}, request_file_system_optimization=False
    )
    assert not handler.apply_configuration(
        {"network": "wifi", "meas-lock-missing-value": 123}, request_file_system_optimization=False
    )


@pytest.mark.parametrize("value", ["true", "None", "a'b\\c & <tag>"])
def test_missing_value_round_trips_through_remote_configuration(config_handler, monkeypatch, value):
    handler, _, files, _ = config_handler
    parse = load_module("test_micro_url_parse", ROOT / "lib-external/microUrllib/microUrllib/parse.py")
    micro_urllib = types.ModuleType("external.microUrllib")
    micro_urllib.parse = parse
    monkeypatch.setitem(sys.modules, "external.microUrllib", micro_urllib)
    source = (APP / "ota.py").read_text()
    tree = ast.parse(source)
    decoder = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "urlDecodeComponentForKeys")
    namespace = {"logging": logging}
    exec(compile(ast.Module(body=[decoder], type_ignores=[]), "ota.py", "exec"), namespace)

    handler.cfg._MEAS_LOCK_MISSING_VALUE = value
    params = handler.stringParamsToDict(handler.get_URI_param())
    namespace["urlDecodeComponentForKeys"](params)
    assert params["meas-lock-missing-value"] == value
    assert handler.apply_configuration(params, request_file_system_optimization=False)
    generated = ast.parse(files[handler.config_file])
    assignment = next(
        node for node in generated.body
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_MEAS_LOCK_MISSING_VALUE" for target in node.targets)
    )
    assert ast.literal_eval(assignment.value) == value


def test_apply_rejects_missing_snapshot(config_handler):
    handler, utils, _, locked_file = config_handler
    utils.deleteFlagFile(locked_file.FLAG_FILE)
    assert not handler.apply_configuration({"network": "wifi", "meas-locked": "True"}, request_file_system_optimization=False)
    assert not utils.existsFlagFile(locked_file.FLAG_FILE)


@pytest.fixture
def web_resources(config_handler):
    handler, utils, files, locked_file = config_handler
    utils.configuration_handler = handler
    source = (ROOT / "insighioNode/web_server.py").read_text()
    tree = ast.parse(source)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name in ("Config", "LockedMeasurements")]
    namespace = {"logging": logging}
    exec(compile(ast.Module(body=classes, type_ignores=[]), "web_server.py", "exec"), namespace)
    return namespace, handler, utils, files, locked_file


def test_disabling_lock_retains_snapshot_for_remote_reenable(config_handler):
    handler, _, files, locked_file = config_handler
    snapshot = locked_file.load()
    assert handler.apply_configuration({"network": "wifi", "meas-locked": "False"}, request_file_system_optimization=False)
    assert "_MEAS_LOCKED=False" in files[handler.config_file]
    assert locked_file.load() == snapshot
    assert handler.apply_configuration({"network": "wifi", "meas-locked": "True"}, request_file_system_optimization=False)
    assert locked_file.load() == snapshot


def test_corrupt_snapshot_can_be_replaced_explicitly(web_resources):
    namespace, handler, utils, _, locked_file = web_resources
    utils.writeToFlagFile(locked_file.FLAG_FILE, "invalid")
    assert not handler.apply_configuration({"network": "wifi", "meas-locked": "True"}, request_file_system_optimization=False)
    assert namespace["LockedMeasurements"]().post({"enabled": True, "measurements": {"temp": "Cel"}}) == ({}, 200)
    assert locked_file.load() == {"temp": "Cel"}


def test_web_save_keeps_snapshot_out_of_cloud_configuration_log(web_resources):
    namespace, handler, utils, files, locked_file = web_resources
    data = {
        "queryParams": {"network": "wifi", "meas-locked": "True"},
        "encodedParams": {},
        "requestFileSystemOptimization": "false",
    }
    assert namespace["LockedMeasurements"]().post({"enabled": True, "measurements": {"new_sensor": "Cel"}}) == ({}, 200)
    assert namespace["Config"]().post(data) == ({}, 200)
    assert locked_file.load() == {"new_sensor": "Cel"}
    log = utils.readFromFlagFile("/configLog")
    assert "meas-locked=True" in log
    assert "new_sensor" not in log
    assert "_MEAS_LOCKED=True" in files[handler.config_file]
    assert namespace["LockedMeasurements"]().get({}) == ({"new_sensor": "Cel"}, 200)


def test_web_save_reports_configuration_validation_failure(web_resources, monkeypatch):
    namespace, handler, _, files, _ = web_resources
    monkeypatch.setattr(logging, "exception", lambda *args: None)
    data = {
        "queryParams": {"network": "wifi", "period": "1+"},
        "encodedParams": {},
        "requestFileSystemOptimization": "false",
    }
    assert namespace["Config"]().post(data) == ({"error": "configuration_validation_failed"}, 500)
    assert handler.config_file not in files


@pytest.mark.parametrize("failure", ["write", "rename"])
def test_web_save_reports_storage_failure_without_installing_config(web_resources, monkeypatch, failure):
    namespace, handler, utils, files, _ = web_resources
    monkeypatch.setattr(utils, "writeToFile" if failure == "write" else "renameFile", lambda *args: False)
    data = {
        "queryParams": {"network": "wifi"},
        "encodedParams": {},
        "requestFileSystemOptimization": "false",
    }
    assert namespace["Config"]().post(data) == ({"error": "configuration_storage_failed"}, 500)
    assert handler.config_file not in files


def test_web_save_reports_unexpected_failure_without_exposing_exception(web_resources, monkeypatch):
    namespace, handler, _, _, _ = web_resources
    monkeypatch.setattr(logging, "exception", lambda *args: None)

    def fail(*args):
        raise RuntimeError("sensitive detail")

    monkeypatch.setattr(handler, "apply_configuration", fail)
    data = {"queryParams": {"network": "wifi"}, "requestFileSystemOptimization": "false"}
    assert namespace["Config"]().post(data) == ({"error": "configuration_apply_failed"}, 500)


def test_snapshot_api_rejects_invalid_data_and_write_failure(web_resources, monkeypatch):
    namespace, _, utils, _, locked_file = web_resources
    api = namespace["LockedMeasurements"]()
    before = locked_file.load()
    assert api.post({"enabled": True, "measurements": {"temp": None}})[1] == 400
    assert api.post({"enabled": "True", "measurements": before})[1] == 400
    monkeypatch.setattr(utils, "writeToFlagFile", lambda name, content: False)
    assert api.post({"enabled": True, "measurements": {"new": "V"}})[1] == 500
    assert locked_file.load() == before


def test_snapshot_api_preserves_disabled_and_unchanged_snapshots(web_resources, monkeypatch):
    namespace, _, utils, _, locked_file = web_resources
    api = namespace["LockedMeasurements"]()
    before = locked_file.load()
    writes = []
    monkeypatch.setattr(utils, "writeToFlagFile", lambda name, content: writes.append(name) or True)
    assert api.post({"enabled": False, "measurements": None}) == ({}, 200)
    assert api.post({"enabled": True, "measurements": before}) == ({}, 200)
    assert writes == []
    assert locked_file.load() == before

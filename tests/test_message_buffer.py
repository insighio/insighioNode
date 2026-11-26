import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


class TestMessageBuffer(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        package = types.ModuleType("buffer_test")
        package.__path__ = []
        cfg = types.ModuleType("buffer_test.cfg")
        cfg.get = lambda name: {"device_id": "device", "_BATCH_UPLOAD_MESSAGE_BUFFER": 2}.get(name)
        utils = types.ModuleType("utils")
        utils.decorateFlagPath = lambda name: str(root / name.lstrip("/"))
        utils.existsFile = lambda name: os.path.exists(name)
        utils.readFromFlagFile = lambda name: ""
        utils.get_var_from_module = lambda module, name: getattr(module, name, None)

        def delete_file(path):
            try:
                os.remove(path)
                return True
            except OSError:
                return False

        utils.deleteFile = delete_file
        utime = types.ModuleType("utime")
        utime.sleep_ms = lambda duration: None
        utime.time = lambda: 100
        device_info = types.ModuleType("device_info")
        device_info.__path__ = []
        device_info.wdt_reset = Mock()
        rtc = types.ModuleType("device_info.rtc")
        rtc.system_time = lambda: (1700000000, True)
        rtc._ESP32_SYS_TIME_OFFSET = 946684800
        self.modules = patch.dict(
            sys.modules,
            {
                "buffer_test": package,
                "buffer_test.cfg": cfg,
                "utils": utils,
                "uos": os,
                "utime": utime,
                "device_info": device_info,
                "device_info.rtc": rtc,
            },
        )
        self.modules.start()
        self.addCleanup(self.modules.stop)
        source = Path(__file__).resolve().parents[1] / "insighioNode/apps/demo_console/message_buffer.py"
        spec = importlib.util.spec_from_file_location("buffer_test.message_buffer", source)
        self.buffer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.buffer)
        self.buffer.logging = Mock()
        self.utils = utils
        self.root = root
        self.network = types.SimpleNamespace(
            create_message=lambda device_id, data: json.dumps(data),
            send_message=Mock(return_value=True),
        )

    def test_write_failure_is_reported_without_losing_existing_measurements(self):
        self.assertTrue(self.buffer.store_measurement({"n": 1}, True))
        with patch.object(self.buffer.uos, "rename", side_effect=OSError("storage full")):
            self.assertFalse(self.buffer.store_measurement({"n": 2}, True))
        self.assertEqual(self.buffer.buffered_measurements_count(), 1)
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(json.loads(self.network.send_message.call_args.args[1]), {"n": 1})

    def test_failed_or_uncertain_uploads_and_exceptions_remain_queued(self):
        self.assertTrue(self.buffer.store_measurement({"n": 1}, True))
        for result in (False, None, RuntimeError("send failed")):
            self.network.send_message.side_effect = result if isinstance(result, Exception) else None
            self.network.send_message.return_value = result
            self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
            self.assertEqual(self.buffer.buffered_measurements_count(), 1)
        self.network.send_message.side_effect = None
        self.network.send_message.return_value = True
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.buffer.buffered_measurements_count(), 0)

    def test_interrupted_record_creation_and_update_are_recovered(self):
        handle = self.buffer.store_measurement_with_handle({"n": 1}, True)
        with patch.object(self.buffer.uos, "rename", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.buffer.update_stored_measurement(handle, {"n": 1, "extra": 2})
        self.assertEqual(self.buffer.buffered_measurements_count(), 1)
        with patch.object(self.buffer.uos, "rename", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.buffer.store_measurement({"n": 2}, True)
        self.assertEqual(self.buffer.buffered_measurements_count(), 2)
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        sent = [json.loads(call.args[1]) for call in self.network.send_message.call_args_list]
        self.assertEqual(sent, [{"n": 1, "extra": 2}, {"n": 2}])

    def test_incomplete_temporary_write_does_not_replace_original(self):
        handle = self.buffer.store_measurement_with_handle({"n": 1}, True)
        temporary = self.root / "measurements.queue" / (handle + ".tmp")
        temporary.write_text('{"n":')
        self.assertEqual(self.buffer.buffered_measurements_count(), 1)
        self.assertFalse(temporary.exists())
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(json.loads(self.network.send_message.call_args.args[1]), {"n": 1})

    def test_secondary_failure_does_not_prevent_primary_delivery(self):
        self.assertTrue(self.buffer.store_measurement({"n": 1}, True))
        self.network.is_secondary_transfer_protocol_enabled = True
        self.network.create_secondary_message = Mock(side_effect=RuntimeError("secondary failed"))
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        sent = json.loads(self.network.send_message.call_args.args[1])
        self.assertEqual(sent["secondary_message_send_status"], {"value": 0})
        self.assertEqual(self.buffer.buffered_measurements_count(), 0)

    def test_update_uses_its_handle_and_preserves_original_if_write_fails(self):
        first = self.buffer.store_measurement_with_handle({"n": 1}, True)
        second = self.buffer.store_measurement_with_handle({"n": 2}, True)
        self.assertTrue(self.buffer.update_stored_measurement(first, {"n": 1, "extra": 3}))
        with patch.object(self.buffer, "_write_record", return_value=False):
            self.assertFalse(self.buffer.update_stored_measurement(second, {"n": 99}))
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        sent = [json.loads(call.args[1]) for call in self.network.send_message.call_args_list]
        self.assertEqual(sent, [{"n": 1, "extra": 3}, {"n": 2}])

    def test_legacy_recovery_files_are_preserved_on_interruption(self):
        (self.root / "measurements.log.up").write_text('{"n":1}\n')
        (self.root / "measurements.log").write_text('{"n":2}\n')
        self.assertTrue(self.buffer.store_measurement({"n": 3}, True))
        self.network.send_message.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.buffer.parse_stored_measurements_and_upload(self.network)
        self.assertEqual(self.buffer.buffered_measurements_count(), 3)
        self.network.send_message.side_effect = None
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.buffer.buffered_measurements_count(), 0)

    def test_failed_legacy_batch_is_retained_and_can_be_replayed(self):
        (self.root / "measurements.log.up").write_text('{"n":1}\n{"n":2}\n')
        self.network.send_message.side_effect = [True, False]
        self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.buffer.buffered_measurements_count(), 2)
        self.network.send_message.side_effect = None
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.buffer.buffered_measurements_count(), 0)

    def test_interrupted_acknowledgment_retains_updated_record(self):
        handle = self.buffer.store_measurement_with_handle({"n": 1}, True)
        self.assertTrue(self.buffer.update_stored_measurement(handle, {"n": 1, "extra": 2}))
        original_delete = self.utils.deleteFile

        def interrupted_delete(path):
            if path.endswith(".updated"):
                raise KeyboardInterrupt()
            return original_delete(path)

        with patch.object(self.utils, "deleteFile", side_effect=interrupted_delete):
            with self.assertRaises(KeyboardInterrupt):
                self.buffer.parse_stored_measurements_and_upload(self.network)
        self.assertEqual(self.buffer.buffered_measurements_count(), 1)
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(json.loads(self.network.send_message.call_args.args[1]), {"n": 1, "extra": 2})

    def test_buffer_limit_preserves_old_records(self):
        self.assertTrue(self.buffer.store_measurement({"n": 1}))
        self.assertTrue(self.buffer.store_measurement({"n": 2}))
        self.assertFalse(self.buffer.store_measurement({"n": 3}))
        self.assertEqual(self.buffer.buffered_measurements_count(), 2)

    def test_unstored_measurement_is_sent_directly_without_replacing_queued_data(self):
        self.assertTrue(self.buffer.store_measurement({"n": 1}, True))
        network = types.ModuleType("buffer_test.wifi")
        network.init = Mock()
        network.is_connected = Mock(return_value=True)
        network.create_message = self.network.create_message
        network.send_message = Mock(side_effect=[False, True])
        scenario_utils = types.ModuleType("buffer_test.scenario_utils")
        dictionary_utils = types.ModuleType("buffer_test.dictionary_utils")
        dictionary_utils.set_value_int = lambda *args: None
        machine = types.ModuleType("machine")
        machine.RTC = Mock()
        external = types.ModuleType("external")
        external.__path__ = []
        senml = types.ModuleType("external.kpn_senml")
        senml.__path__ = []
        unit = types.ModuleType("external.kpn_senml.senml_unit")
        unit.SenmlSecondaryUnits = types.SimpleNamespace(SENML_SEC_UNIT_MILLISECOND="ms")
        utime = sys.modules["utime"]
        utime.ticks_ms = lambda: 1
        utime.ticks_diff = lambda a, b: a - b
        utime.ticks_add = lambda a, b: a + b
        utime.gmtime = lambda: (2025,)
        utime.time_ns = lambda: 0
        sys.modules["device_info"].set_led_color = Mock()
        self.utils.existsFlagFile = lambda name: False
        self.buffer.cfg.get = lambda name: {"network": "wifi", "device_id": "device"}.get(name)
        modules = {
            "buffer_test.message_buffer": self.buffer,
            "buffer_test.scenario_utils": scenario_utils,
            "buffer_test.dictionary_utils": dictionary_utils,
            "buffer_test.wifi": network,
            "machine": machine,
            "external": external,
            "external.kpn_senml": senml,
            "external.kpn_senml.senml_unit": unit,
        }
        source = Path(__file__).resolve().parents[1] / "insighioNode/apps/demo_console/scenario.py"
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("buffer_test.scenario", source)
            scenario = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(scenario)
            scenario.logging = Mock()
            scenario.executeDeviceConfigurationUpload = Mock()
            self.assertFalse(scenario.executeConnectAndUpload(self.buffer.cfg, {"n": 2}, True, True, None))
            sent = [json.loads(call.args[1]) for call in network.send_message.call_args_list]
            self.assertEqual(sent, [{"n": 1}, {"n": 2}])
            network.send_message.reset_mock()
            network.send_message.side_effect = None
            network.send_message.return_value = True
            with patch.object(self.buffer, "parse_stored_measurements_and_upload", side_effect=OSError("storage unavailable")):
                self.assertFalse(scenario.executeConnectAndUpload(self.buffer.cfg, {"n": 3}, True, True, None))
            self.assertEqual(json.loads(network.send_message.call_args.args[1]), {"n": 3})

        self.assertEqual(self.buffer.buffered_measurements_count(), 1)


if __name__ == "__main__":
    unittest.main()

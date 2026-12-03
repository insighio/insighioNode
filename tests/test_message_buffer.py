import importlib.util
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


class TestStreamingMessageBuffer(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = pathlib.Path(directory.name)
        utils = types.ModuleType("utils")
        utils.decorateFlagPath = lambda name: str(self.directory / name)
        utils.existsFlagFile = lambda name: (self.directory / name).exists()
        utils.renameFile = self.rename
        utils.deleteFlagFile = self.delete
        utils.appendToFlagFile = self.append
        utils.readFromFlagFile = Mock(side_effect=AssertionError("Whole-file reads are forbidden"))
        utils.get_var_from_module = lambda module, name: getattr(module, name, None)
        self.utils = utils

        package = types.ModuleType("buffer_test")
        package.__path__ = []
        cfg = types.ModuleType("buffer_test.cfg")
        cfg.get = lambda key: {"device_id": "device", "_BATCH_UPLOAD_MESSAGE_BUFFER": 1000}.get(key)
        package.cfg = cfg
        rtc = types.ModuleType("device_info.rtc")
        rtc.system_time = Mock(return_value=(1000, True))
        rtc._ESP32_SYS_TIME_OFFSET = 0
        device_info = types.ModuleType("device_info")
        device_info.wdt_reset = Mock()
        utime = types.ModuleType("utime")
        utime.sleep_ms = Mock()
        modules = {
            "buffer_test": package,
            "buffer_test.cfg": cfg,
            "device_info": device_info,
            "device_info.rtc": rtc,
            "utime": utime,
            "utils": utils,
        }
        module_patch = patch.dict(sys.modules, modules)
        module_patch.start()
        self.addCleanup(module_patch.stop)
        filename = pathlib.Path(__file__).resolve().parents[1] / "insighioNode/apps/demo_console/message_buffer.py"
        spec = importlib.util.spec_from_file_location("buffer_test.message_buffer", filename)
        self.buffer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.buffer)
        self.buffer.logging = Mock()
        self.network = types.SimpleNamespace(
            create_message=Mock(side_effect=lambda cfg, data: data),
            send_message=Mock(return_value=True),
            create_secondary_message=Mock(side_effect=lambda cfg, data: data.copy()),
            send_secondary_message=Mock(return_value=True),
        )

    def rename(self, source, destination):
        pathlib.Path(source).rename(destination)
        return True

    def delete(self, name):
        (self.directory / name).unlink()
        return True

    def append(self, name, data):
        with (self.directory / name).open("a") as stream:
            stream.write(data)
        return True

    def write_records(self, suffix, records):
        path = self.directory / ("measurements.log" + suffix)
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        return path

    def uploaded_ids(self):
        return [call.args[1]["id"] for call in self.network.send_message.call_args_list]

    def test_streams_large_file_and_keeps_concurrent_appends(self):
        path = self.write_records("", ({"id": number} for number in range(1000)))
        network = self.network

        class StreamingOnlyFile:
            def __init__(self, filename, mode):
                self.stream = open(filename, mode)
                self.lines_read = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def __iter__(self):
                return self

            def __next__(self):
                if self.lines_read > network.send_message.call_count:
                    raise AssertionError("Records must be uploaded before reading the next line")
                line = next(self.stream)
                self.lines_read += 1
                return line

            def read(self, *args):
                raise AssertionError("Whole-file reads are forbidden")

            def readlines(self, *args):
                raise AssertionError("Whole-file reads are forbidden")

        def send(cfg, data):
            if data["id"] == 0:
                self.append("measurements.log", '{"id":1000}\n')
            return True

        self.network.send_message.side_effect = send
        with patch.object(self.buffer, "open", StreamingOnlyFile, create=True):
            self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.uploaded_ids(), list(range(1000)))
        self.assertEqual(path.read_text(), '{"id":1000}\n')
        self.assertFalse((self.directory / "measurements.log.up.new").exists())
        self.utils.readFromFlagFile.assert_not_called()

    def test_uploads_current_then_legacy_and_retains_original_failed_record(self):
        current = {"id": 1, "diff_dt": {"value": 100}}
        path = self.write_records("", [current])
        legacy = self.write_records(".up", [{"id": 2}, {"id": 3}])
        self.buffer.update_timestamp_based_on_diff_dt = Mock(side_effect=lambda data, rounded: data.update(dt={"value": 60}))

        def send(cfg, data):
            if data["id"] == 2:
                self.assertEqual(json.loads(path.read_text()), current)
                return None
            return data["id"] != 1

        self.network.send_message.side_effect = send

        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.uploaded_ids(), [1, 2, 3])
        self.assertEqual(json.loads(path.read_text()), current)
        self.assertFalse(legacy.exists())
        self.assertEqual(self.buffer.update_timestamp_based_on_diff_dt.call_count, 3)

    def test_preserves_secondary_protocol_status_handling(self):
        path = self.write_records("", [{"id": 1}, {"id": 2}])
        self.network.is_secondary_transfer_protocol_enabled = True
        self.network.send_message.side_effect = [False, True]
        self.network.send_secondary_message.side_effect = [False, True]

        self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(json.loads(path.read_text()), {"id": 1})
        self.assertEqual(self.network.send_secondary_message.call_count, 2)
        self.assertEqual(
            [call.args[1]["secondary_message_send_status"]["value"] for call in self.network.send_message.call_args_list],
            [0, 1],
        )

    def test_retains_malformed_records_and_send_exceptions(self):
        path = self.write_records("", [{"id": 1}, {"id": 2}])
        path.write_text('\nnot-json\n{"id":1}\n{"id":2}')
        self.network.send_message.side_effect = [RuntimeError("network failed"), True]

        self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(path.read_text(), 'not-json\n{"id":1}\n')
        self.assertEqual(self.uploaded_ids(), [1, 2])
        self.assertEqual(self.buffer.logging.exception.call_count, 2)

    def test_retry_write_failure_keeps_entire_snapshot_and_legacy(self):
        self.write_records("", [{"id": 1}, {"id": 2}])
        legacy = self.write_records(".up", [{"id": 3}])
        self.network.send_message.return_value = False
        self.utils.appendToFlagFile = Mock(return_value=False)

        self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
        snapshot = self.directory / "measurements.log.up.new"
        self.assertEqual([json.loads(line)["id"] for line in snapshot.read_text().splitlines()], [1, 2])
        self.assertTrue(legacy.exists())
        self.assertEqual(self.uploaded_ids(), [1])
        self.buffer.logging.exception.assert_called_once()

    def test_resumes_snapshot_without_overwriting_it_or_uploading_new_appends(self):
        active = self.write_records("", [{"id": 3}])
        self.write_records(".up.new", [{"id": 1}])
        self.write_records(".up", [{"id": 2}])

        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.uploaded_ids(), [1, 2])
        self.assertEqual(json.loads(active.read_text()), {"id": 3})
        self.assertTrue(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertEqual(self.uploaded_ids(), [1, 2, 3])
        self.assertFalse(active.exists())

    def test_rename_failure_leaves_original_files_untouched(self):
        active = self.write_records("", [{"id": 1}])
        legacy = self.write_records(".up", [{"id": 2}])
        self.utils.renameFile = Mock(return_value=False)

        self.assertFalse(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.assertTrue(active.exists())
        self.assertTrue(legacy.exists())
        self.network.send_message.assert_not_called()

    def test_no_buffer_returns_none(self):
        self.assertIsNone(self.buffer.parse_stored_measurements_and_upload(self.network))
        self.network.send_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()

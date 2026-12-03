import importlib.util
import pathlib
import re
import sys
import types
import unittest
from unittest.mock import Mock, patch


ROOT = pathlib.Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.now = 0

    def sleep_ms(self, duration):
        self.now += duration


class UART:
    def __init__(self, clock, responses):
        self.clock = clock
        self.responses = responses
        self.pending = []

    def any(self):
        return bool(self.pending and self.pending[0][0] <= self.clock.now)

    def readline(self):
        return self.pending.pop(0)[1]

    def write(self, command):
        self.pending = [(self.clock.now + delay, line.encode()) for delay, line in self.responses]
        return len(command)


class TestBG600Xtra(unittest.TestCase):
    def setUp(self):
        self.modules_patch = patch.dict(sys.modules, {})
        self.modules_patch.start()
        self.addCleanup(self.modules_patch.stop)
        self.clock = Clock()
        utime = types.ModuleType("utime")
        utime.sleep_ms = self.clock.sleep_ms
        utime.ticks_ms = lambda: self.clock.now
        utime.ticks_diff = lambda a, b: a - b
        utime.ticks_add = lambda a, b: a + b
        machine = types.ModuleType("machine")
        machine.Pin = Mock()
        machine.UART = Mock()
        device_info = types.ModuleType("device_info")
        device_info.wdt_reset = Mock()
        device_info.get_device_id = lambda: ("test-device", None)
        gps_module = types.ModuleType("external.micropyGPS.micropyGPS")
        gps_module.MicropyGPS = Mock()
        package = types.ModuleType("xtra_test_modem")
        package.__path__ = []
        sys.modules.update(
            {
                "utime": utime,
                "ure": re,
                "machine": machine,
                "device_info": device_info,
                "utils": types.ModuleType("utils"),
                "external": types.ModuleType("external"),
                "external.micropyGPS": types.ModuleType("external.micropyGPS"),
                "external.micropyGPS.micropyGPS": gps_module,
                "xtra_test_modem": package,
            }
        )
        self.load("xtra_test_modem.modem_base", "insighioNode/lib/networking/modem/modem_base.py")
        self.driver = self.load("xtra_test_modem.modem_bg600", "insighioNode/lib/networking/modem/modem_bg600.py")
        self.driver.logging = Mock()
        self.modem = self.driver.ModemBG600(None, None, None, None)

    def load(self, name, filename):
        spec = importlib.util.spec_from_file_location(name, ROOT / filename)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    def configure_responder(self, settings, failed_command=None):
        def respond(command, *args):
            if command == failed_command:
                return False, ["ERROR"]
            if command == "AT+QGPSXTRA?":
                return True, ["+QGPSXTRA: " + settings["enable"]]
            if command.startswith("AT+QGPSXTRA="):
                settings["enable"] = command.split("=")[1]
            elif command.startswith("AT+QGPSCFG="):
                key = command.split('"')[1]
                if command.endswith('"'):
                    return True, ['+QGPSCFG: "{}",{}'.format(key, settings[key])]
                settings[key] = command.rsplit(",", 1)[1]
            return True, ["APP RDY" if command == "AT+CFUN=1,1" else "OK"]

        self.modem.send_at_cmd = Mock(side_effect=respond)
        return self.modem.send_at_cmd

    def test_provisioning_writes_only_changes_and_reboots_once(self):
        settings = {"enable": "0", "xtrafilesize": "3", "xtra_autodownload": "1", "xtra_ntp": "1"}
        sender = self.configure_responder(settings)
        self.modem._last_prioritization_is_gnss = True
        self.assertTrue(self.modem.configure_gps_xtra())
        self.assertIsNone(self.modem._last_prioritization_is_gnss)
        commands = [call.args[0] for call in sender.call_args_list]
        self.assertIn("AT+QGPSXTRA=1", commands)
        self.assertIn('AT+QGPSCFG="xtra_autodownload",0', commands)
        self.assertNotIn('AT+QGPSCFG="xtrafilesize",3', commands)
        self.assertEqual(commands.count("AT+CFUN=1,1"), 1)

        sender.reset_mock()
        self.assertTrue(self.modem.configure_gps_xtra())
        self.assertEqual(len(sender.call_args_list), 4)
        self.assertNotIn("AT+CFUN=1,1", [call.args[0] for call in sender.call_args_list])

    def test_unsupported_provisioning_does_not_write(self):
        self.modem.send_at_cmd = Mock(return_value=(False, ["ERROR"]))
        self.assertFalse(self.modem.configure_gps_xtra())
        self.modem.send_at_cmd.assert_called_once_with("AT+QGPSXTRA?", 3000)

    def test_partial_provisioning_is_rebooted_but_not_reported_ready(self):
        settings = {"enable": "0", "xtrafilesize": "3", "xtra_autodownload": "1", "xtra_ntp": "1"}
        sender = self.configure_responder(settings, 'AT+QGPSCFG="xtra_autodownload",0')
        self.assertFalse(self.modem.configure_gps_xtra())
        self.assertIn("AT+CFUN=1,1", [call.args[0] for call in sender.call_args_list])

    def test_failed_priority_change_is_retried_and_wwan_settles(self):
        self.modem.reset_uart = Mock()
        self.modem.send_at_cmd = Mock(side_effect=[(False, ["ERROR"]), (True, ["OK"])])
        self.assertFalse(self.modem.prioritizeWWAN())
        self.assertIsNone(self.modem._last_prioritization_is_gnss)
        self.assertTrue(self.modem.prioritizeWWAN())
        self.assertEqual(self.clock.now, 500)

    def prepare_download(self, responses, validity=0, time_ready=True):
        self.modem.uart = UART(self.clock, responses)
        actual_send = self.modem.send_at_cmd
        self.modem.get_gps_xtra_validity = Mock(side_effect=[validity, 72])
        self.modem._gps_xtra_has_time = Mock(return_value=time_ready)

        def send(command, *args):
            if command == 'AT+QGPSCFG="xtra_apn"':
                return True, ['+QGPSCFG: "xtra_apn",0,"internet"', "OK"]
            return actual_send(command, *args)

        self.modem.send_at_cmd = Mock(side_effect=send)

    def test_cached_assistance_skips_download(self):
        self.prepare_download([], validity=48)
        self.assertTrue(self.modem.prepare_gps_xtra("internet", "IP"))
        self.assertEqual(self.modem.send_at_cmd.call_count, 1)

    def test_download_waits_past_ok_for_delayed_urc(self):
        self.prepare_download([(0, "OK"), (250, '+QGPSURC: "XTRA_DL",0')])
        self.assertTrue(self.modem.prepare_gps_xtra("internet", "IP"))
        self.assertGreaterEqual(self.clock.now, 250)
        self.assertEqual(self.modem.get_gps_xtra_validity.call_count, 2)

    def test_ok_without_completion_times_out(self):
        self.prepare_download([(0, "OK")])
        self.assertFalse(self.modem.prepare_gps_xtra("internet", "IP"))
        self.assertEqual(self.clock.now, 80000)
        self.assertEqual(self.modem.get_gps_xtra_validity.call_count, 1)

    def test_failed_download_or_at_error(self):
        for responses in (
            [(0, "OK"), (100, '+QGPSURC: "XTRA_DL",-1')],
            [(0, "+CME ERROR: 505")],
        ):
            with self.subTest(responses=responses):
                self.prepare_download(responses)
                self.assertFalse(self.modem.prepare_gps_xtra("internet", "IP"))

    def test_download_success_still_requires_valid_data_and_time(self):
        for hours, time_ready in ((0, True), (72, False), (None, True)):
            with self.subTest(hours=hours, time_ready=time_ready):
                self.prepare_download([(0, "OK"), (50, '+QGPSURC: "XTRA_DL",0')], time_ready=time_ready)
                self.modem.get_gps_xtra_validity.side_effect = [0, hours]
                self.assertFalse(self.modem.prepare_gps_xtra("internet", "IP"))

    def test_cached_file_can_restore_time_without_download_urc(self):
        self.prepare_download([(0, "OK")], validity=48)
        self.modem._gps_xtra_has_time.side_effect = [False, False, True, True]
        self.assertTrue(self.modem.prepare_gps_xtra("internet", "IP"))
        self.assertLess(self.clock.now, 40000)

    def test_cached_file_missing_time_has_bounded_wait(self):
        self.prepare_download([(0, "OK")], validity=48, time_ready=False)
        self.assertFalse(self.modem.prepare_gps_xtra("internet", "IP"))
        self.assertGreaterEqual(self.clock.now, 40000)
        self.assertLess(self.clock.now, 41000)

    def test_validity_is_hours_and_empty_time_is_not_ready(self):
        self.modem.send_at_cmd = Mock(
            side_effect=[
                (True, ['+QGPSCFG: "xtra_info",168,"2026/12/03,06:00:00"', "OK"]),
                (True, ['+QGPSXTRATIME: ""', "OK"]),
                (True, ['+QGPSXTRATIME: "2026/12/03,12:00:00"', "OK"]),
                (True, ["unexpected", "OK"]),
                (True, ['+QGPSCFG: "xtra_info",10080,"2026/12/03,06:00:00"', "OK"]),
            ]
        )
        self.assertEqual(self.modem.get_gps_xtra_validity(), 168)
        self.assertFalse(self.modem._gps_xtra_has_time())
        self.assertTrue(self.modem._gps_xtra_has_time())
        self.assertIsNone(self.modem.get_gps_xtra_validity())
        self.assertIsNone(self.modem.get_gps_xtra_validity())

    def test_ipv6_apn_is_written_only_when_different(self):
        self.modem.send_at_cmd = Mock(
            side_effect=[(True, ['+QGPSCFG: "xtra_apn",0,"old"']), (True, ["OK"])]
        )
        self.modem.get_gps_xtra_validity = Mock(return_value=72)
        self.modem._gps_xtra_has_time = Mock(return_value=True)
        self.assertTrue(self.modem.prepare_gps_xtra("internet", "IPV6"))
        self.modem.send_at_cmd.assert_any_call('AT+QGPSCFG="xtra_apn",1,"internet"', 3000)

    def load_application(self, enabled=True, network="cellular"):
        networking = types.ModuleType("networking")
        networking.cellular = Mock(MODEM_CONNECTED=2)
        networking.cellular.connect.return_value = (2, 0, 0, 0, 0)
        networking.cellular.get_modem_instance.return_value = Mock()
        rtc = types.ModuleType("device_info.rtc")
        rtc.system_time = Mock()
        package = types.ModuleType("xtra_test_app")
        package.__path__ = []
        dictionary = types.ModuleType("xtra_test_app.dictionary_utils")

        def set_value(values, key, value, *args):
            values[key] = value

        for name in ("set_value", "set_value_float", "set_value_int"):
            setattr(dictionary, name, set_value)
        sys.modules.update(
            {
                "networking": networking,
                "device_info.rtc": rtc,
                "xtra_test_app": package,
                "xtra_test_app.dictionary_utils": dictionary,
                "external.kpn_senml": types.ModuleType("external.kpn_senml"),
            }
        )
        for name, classes in (
            ("senml_pack_json", ("SenmlPackJson",)),
            ("senml_record", ("SenmlRecord",)),
            ("senml_unit", ("SenmlUnits", "SenmlSecondaryUnits")),
        ):
            module = types.ModuleType("external.kpn_senml." + name)
            for class_name in classes:
                setattr(module, class_name, Mock())
            sys.modules[module.__name__] = module
        app = self.load("xtra_test_app.cellular", "insighioNode/apps/demo_console/cellular.py")
        app.logging = self.driver.logging
        cfg = Mock()
        settings = {"_MEAS_GPS_XTRA_ENABLE": enabled, "network": network, "_APN": "internet", "_IP_VERSION": "IP"}
        cfg.get.side_effect = settings.get
        cfg.has.return_value = False
        modem = networking.cellular.get_modem_instance.return_value
        modem.is_gps_on.side_effect = [False, True]
        modem.get_gps_position.return_value = (None, (38, 0, "N"), (23, 0, "E"), 6, 1.0)
        return app, cfg, modem

    def test_application_orders_network_assistance_gnss_without_opening_transport(self):
        app, cfg, modem = self.load_application()
        calls = Mock()
        calls.attach_mock(modem, "modem")
        calls.attach_mock(app.cellular.connect, "register")
        app.transfer_client = Mock()
        transfer = app.transfer_client
        values = {}
        self.assertTrue(app.get_gps_position(cfg, values))
        names = [call[0] for call in calls.mock_calls]
        self.assertLess(names.index("register"), names.index("modem.prepare_gps_xtra"))
        self.assertLess(names.index("modem.prepare_gps_xtra"), names.index("modem.prioritizeGNSS"))
        self.assertLess(names.index("modem.prioritizeGNSS"), names.index("modem.set_gps_state"))
        transfer.disconnect.assert_called_once()
        self.assertIsNone(app.transfer_client)
        modem.connect.assert_not_called()
        self.assertTrue(values["gps_xtra_ready"])
        self.assertIn("gps_xtra_dur", values)
        self.assertIn("gps_total_dur", values)

    def test_disabled_or_noncellular_path_does_not_prepare_assistance(self):
        for enabled, network in ((None, "cellular"), (False, "cellular"), (True, "wifi")):
            with self.subTest(enabled=enabled, network=network):
                app, cfg, modem = self.load_application(enabled, network)
                values = {}
                self.assertTrue(app.get_gps_position(cfg, values))
                app.cellular.connect.assert_not_called()
                modem.configure_gps_xtra.assert_not_called()
                self.assertNotIn("gps_xtra_ready", values)
                self.assertNotIn("gps_total_dur", values)

    def test_preparation_failures_restore_gnss_and_still_attempt_fix(self):
        for failure in ("provision", "registration", "download", "io"):
            with self.subTest(failure=failure):
                app, cfg, modem = self.load_application()
                if failure == "provision":
                    modem.configure_gps_xtra.return_value = False
                elif failure == "registration":
                    app.cellular.connect.return_value = (-1, 0, 0, 0, 0)
                elif failure == "download":
                    modem.prepare_gps_xtra.return_value = False
                else:
                    modem.prepare_gps_xtra.side_effect = OSError("UART unavailable")
                values = {}
                self.assertTrue(app.get_gps_position(cfg, values))
                modem.prioritizeGNSS.assert_called_once()
                modem.set_gps_state.assert_any_call(True)
                self.assertFalse(values["gps_xtra_ready"])

    def test_running_gnss_is_not_interrupted_for_assistance(self):
        app, cfg, modem = self.load_application()
        modem.is_gps_on.side_effect = None
        modem.is_gps_on.return_value = True
        self.assertTrue(app.get_gps_position(cfg, {}, keep_open=True))
        app.cellular.connect.assert_not_called()
        modem.set_gps_state.assert_not_called()


if __name__ == "__main__":
    unittest.main()

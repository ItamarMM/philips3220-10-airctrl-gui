import asyncio
import json
import queue
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import ANY, AsyncMock, Mock, patch

from assets.translations.localization import (
    LANGUAGE_CODES,
    LANGUAGE_FLAGS,
    TRANSLATION_KEYS,
    TRANSLATIONS,
    translate,
)
from main import (
    ASSET_ROOT,
    COLORS,
    CoAPSession,
    COAP_SESSION_IDLE_TIMEOUT_SECONDS,
    PhilipsAirTray,
    brightness_controls,
    blend_hex,
    configured_logging_enabled,
    display_number,
    displayed_function_value,
    filter_color,
    FAN_SPEED_OPTIONS,
    FUNCTION_OPTIONS,
    light_mode_controls,
    MODE_OPTIONS,
    mode_control_options,
    mode_name,
    POLL_INTERVAL_OPTIONS,
    read_device,
    remaining_percent,
    timer_expiration_time,
    timer_hour_grid_position,
    timer_duration,
    timer_remaining_minutes,
    timer_status_confirms,
    TIMER_BUTTON_OPTIONS,
    build_icon_image,
    write_device,
)


class DashboardFormattingTests(unittest.TestCase):
    def test_application_icon_has_transparent_background_and_black_artwork(self) -> None:
        icon = build_icon_image(64)
        self.assertEqual(icon.mode, "RGBA")
        self.assertEqual(icon.getpixel((0, 0))[3], 0)
        self.assertEqual(icon.getchannel("A").getextrema(), (0, 255))
        center = icon.getpixel((32, 32))
        self.assertEqual(center[3], 255)
        self.assertLess(max(center[:3]), 30)

    def test_filter_life_uses_remaining_over_total(self) -> None:
        self.assertEqual(remaining_percent(467, 720), 65)
        self.assertEqual(remaining_percent(7053, 9600), 74)

    def test_filter_life_bounds_and_missing_data(self) -> None:
        self.assertEqual(remaining_percent(900, 720), 100)
        self.assertEqual(remaining_percent(-1, 720), 0)
        self.assertIsNone(remaining_percent(1, 0))
        self.assertIsNone(remaining_percent(None, 100))

    def test_filter_life_color_thresholds(self) -> None:
        self.assertEqual(filter_color(50), "#63D58A")
        self.assertEqual(filter_color(49), "#F6B94A")
        self.assertEqual(filter_color(20), "#F6B94A")
        self.assertEqual(filter_color(19), "#FF7777")
        self.assertEqual(filter_color(None), "#9BAAC0")

    def test_mode_label_matches_device_values(self) -> None:
        self.assertEqual(mode_name(0), "Automático")
        self.assertEqual(mode_name(17), "Sueño")
        self.assertEqual(mode_name(18), "Turbo")
        self.assertEqual(mode_name(19), "Medio")

    def test_mode_controls_use_medium_preset_and_fan_speeds(self) -> None:
        self.assertEqual(
            mode_control_options(2),
            (
                "D0310C",
                {
                    "Automático": 0,
                    "Sueño": 17,
                    "Medio": 19,
                    "Turbo": 18,
                },
            ),
        )
        self.assertEqual(
            mode_control_options(1),
            ("D0310C", {"1": 1, "2": 2, "3": 3, "4": 4, "5": 5}),
        )

    def test_function_selection_is_not_replaced_by_stale_device_state(self) -> None:
        self.assertEqual(displayed_function_value(2, 1), 1)
        self.assertEqual(displayed_function_value(2, None), 2)

    def test_mode_button_grid_is_stable_and_only_reconfigures_on_mode_change(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.mode_row = Mock()
        purifier_row = Mock()
        purifier_row.winfo_manager.return_value = "grid"
        fan_row = Mock()
        fan_row.winfo_manager.return_value = ""
        tray.mode_button_rows = {"purifier": purifier_row, "fan": fan_row}
        tray.mode_button_sets = {
            "purifier": {value: Mock() for value in MODE_OPTIONS.values()},
            "fan": {value: Mock() for value in FAN_SPEED_OPTIONS.values()},
        }
        tray.mode_buttons = {}
        tray.mode_layout_key = None
        tray.mode_visual_state = None
        control_field, purifier_options = mode_control_options(2)

        tray._configure_mode_buttons(control_field, purifier_options, 0, True)

        self.assertEqual(len(tray.mode_buttons), 4)
        self.assertIs(tray.mode_buttons, tray.mode_button_sets["purifier"])
        purifier_row.grid.assert_not_called()
        fan_row.grid_remove.assert_not_called()
        for button in tray.mode_buttons.values():
            button.reset_mock()

        tray._configure_mode_buttons(control_field, purifier_options, 0, True)

        purifier_row.grid.assert_not_called()
        fan_row.grid_remove.assert_not_called()
        for button in tray.mode_buttons.values():
            button.configure.assert_not_called()

        control_field, fan_options = mode_control_options(1)
        tray._configure_mode_buttons(control_field, fan_options, 1, True)

        self.assertEqual(len(tray.mode_buttons), 5)
        self.assertIs(tray.mode_buttons, tray.mode_button_sets["fan"])
        fan_row.grid.assert_called_once_with()
        purifier_row.grid_remove.assert_called_once_with()

    def test_refresh_interval_off_label_is_spanish(self) -> None:
        self.assertEqual(POLL_INTERVAL_OPTIONS[-1], (0, "Apagado"))

    def test_selected_refresh_interval_uses_selected_hover_color(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.poll_interval_seconds = 5
        tray.interval_buttons = {1: Mock(), 5: Mock(), 0: Mock()}
        tray.host = "192.168.1.128"
        tray.next_poll = None
        tray.root = Mock()
        tray.root.state.return_value = "withdrawn"
        tray.refresh_in_flight = False
        tray.pending_writes = 0
        tray._save_config = Mock()
        tray._set_message = Mock()

        tray._set_poll_interval(5)

        tray.interval_buttons[5].configure.assert_called_once_with(
            fg_color=COLORS["blue"],
            hover_color=COLORS["blue_hover"],
        )
        tray.interval_buttons[1].configure.assert_called_once_with(
            fg_color=COLORS["card_alt"],
            hover_color=COLORS["track"],
        )

    def test_refresh_controls_grid_fills_the_whole_row(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.root = object()
        tray.icons = {"arrow_sync": object()}
        tray.poll_interval_seconds = 5
        tray.interval_buttons = {}
        tray.refresh = Mock()
        buttons = [Mock() for _ in range(len(POLL_INTERVAL_OPTIONS) + 1)]
        row = Mock()

        with (
            patch("main.ctk.CTkFrame", return_value=row),
            patch("main.ctk.CTkButton", side_effect=buttons),
            patch("main.ctk.CTkFont"),
        ):
            tray._build_refresh_controls()

        row.pack.assert_called_once_with(fill="x", padx=8, pady=(3, 5))
        buttons[0].grid.assert_called_once_with(
            row=0,
            column=0,
            sticky="ew",
            padx=(0, 6),
        )
        for index, (seconds, _label) in enumerate(POLL_INTERVAL_OPTIONS, start=1):
            row.grid_columnconfigure.assert_any_call(
                index,
                weight=1,
                uniform="refresh_intervals",
            )
            buttons[index].grid.assert_called_once_with(
                row=0,
                column=index,
                sticky="ew",
                padx=1,
            )
            self.assertIs(tray.interval_buttons[seconds], buttons[index])

    def test_function_buttons_fill_the_group_row(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.icons = {"power": object()}
        group = Mock()
        row = Mock()
        icon = Mock()
        buttons = [Mock() for _ in FUNCTION_OPTIONS]
        button_factory = Mock(side_effect=buttons)

        with (
            patch("main.ctk.CTkFrame", side_effect=[group, row]),
            patch("main.ctk.CTkLabel", return_value=icon),
            patch("main.ctk.CTkButton", new=button_factory),
            patch("main.ctk.CTkFont"),
        ):
            tray._build_button_group(
                Mock(),
                column=0,
                icon_name="power",
                options=FUNCTION_OPTIONS,
                command=Mock(),
            )

        group.grid.assert_called_once_with(row=0, column=0, sticky="nsew")
        group.grid_rowconfigure.assert_called_once_with(0, minsize=37, weight=1)
        icon.grid.assert_called_once_with(
            row=0,
            column=0,
            padx=(8, 4),
            sticky="w",
        )
        row.grid.assert_called_once_with(
            row=0,
            column=1,
            sticky="ew",
            padx=(0, 6),
            pady=3,
        )
        for call in button_factory.call_args_list:
            self.assertEqual(call.kwargs["height"], 31)

    def test_timer_expiry_uses_local_24_hour_time_and_wraps_midnight(self) -> None:
        now = datetime(2026, 12, 16, 23, 45).astimezone()
        self.assertEqual(
            timer_expiration_time(1, now).strftime("%H:%M"),
            "00:15",
        )
        self.assertEqual(
            timer_expiration_time(3, now).strftime("%H:%M"),
            "01:45",
        )
        self.assertIsNone(timer_expiration_time(0, now))
        with self.assertRaises(ValueError):
            timer_expiration_time(14, now)

    def test_timer_options_omit_30_minutes_but_keep_legacy_status_duration(self) -> None:
        option_values = {value for value, _label in TIMER_BUTTON_OPTIONS}
        self.assertNotIn(1, option_values)
        self.assertEqual(timer_duration(1), timedelta(minutes=30))
        self.assertEqual(timer_duration(2), timedelta(hours=1))

    def test_timer_hour_options_start_after_off_column(self) -> None:
        self.assertEqual(timer_hour_grid_position(0), (0, 1))
        self.assertEqual(timer_hour_grid_position(5), (0, 6))
        self.assertEqual(timer_hour_grid_position(6), (1, 1))
        self.assertEqual(timer_hour_grid_position(11), (1, 6))

    def test_timer_status_confirms_only_fresh_remaining_values(self) -> None:
        self.assertFalse(
            timer_status_confirms(3, {"D03110": 3, "D03211": 60}, 60)
        )
        self.assertFalse(
            timer_status_confirms(1, {"D03110": 1, "D03211": 475}, 475)
        )
        self.assertTrue(
            timer_status_confirms(3, {"D03110": 3, "D03211": 120}, 60)
        )
        self.assertTrue(
            timer_status_confirms(0, {"D03110": 0, "D03211": 475}, 475)
        )

    def test_control_write_stays_visible_until_status_echoes_requested_value(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        host = "192.168.1.128"
        tray.closing = False
        tray.results = queue.Queue()
        tray.pending_writes = 1
        tray.pending_controls = {"D03135": 0}
        tray.optimistic_controls = {}
        tray.pending_timer_value = None
        tray.host = host
        tray.status = {"D03135": 2, "D03137": 1}
        tray.status_host = host
        tray.refresh_requested = False
        tray.refresh_in_flight = False
        tray.connection_badge = Mock()
        tray.message_label = Mock()
        tray.config_error = None
        tray.poll_interval_seconds = 0
        tray.root = Mock()
        tray.root.state.return_value = "normal"
        tray._render_status = Mock()
        tray._set_message = Mock()
        tray._schedule_refresh = Mock()
        tray.results.put(
            ("write", "status", None, host, {"D03135": 0}, 0.1)
        )

        tray._drain_results()

        self.assertEqual(tray.status, {"D03135": 2, "D03137": 1})
        self.assertEqual(tray.optimistic_controls, {"D03135": 0})
        tray._render_status.assert_called_once_with(
            {"D03135": 0, "D03137": 1}
        )
        tray._schedule_refresh.assert_called_once_with(500)

        tray._render_status.reset_mock()
        tray.refresh_in_flight = True
        tray.results.put(
            (
                "refresh",
                "status",
                {"D03135": 2, "D03137": 1},
                host,
                {},
                0.1,
            )
        )

        tray._drain_results()

        self.assertEqual(tray.optimistic_controls, {"D03135": 0})
        tray._render_status.assert_called_once_with(
            {"D03135": 0, "D03137": 1}
        )

        tray._render_status.reset_mock()
        tray.refresh_in_flight = True
        tray.results.put(
            (
                "refresh",
                "status",
                {"D03135": 0, "D03137": 1},
                host,
                {},
                0.1,
            )
        )

        tray._drain_results()

        self.assertEqual(tray.optimistic_controls, {})
        tray._render_status.assert_called_once_with(
            {"D03135": 0, "D03137": 1}
        )

    def test_timer_keeps_acknowledged_selection_when_status_remaining_is_stale(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.pending_timer_value = None
        tray.optimistic_timer_value = 3
        tray.timer_remaining_before_write = 60
        tray.active_timer_value = 3
        tray.timer_deadline_monotonic = 100
        tray.timer_deadline_datetime = datetime(2026, 12, 16, 20, 0).astimezone()
        tray.timer_reported_remaining = None
        tray.timer_buttons = {value: Mock() for value, _label in TIMER_BUTTON_OPTIONS}
        tray._start_timer_countdown = Mock()

        tray._render_timer_controls({"D03110": 3, "D03211": 60})

        self.assertEqual(tray.optimistic_timer_value, 3)
        self.assertEqual(tray.active_timer_value, 3)
        self.assertEqual(tray.timer_deadline_monotonic, 100)
        tray._start_timer_countdown.assert_not_called()

        tray._render_timer_controls({"D03110": 3, "D03211": 120})

        self.assertIsNone(tray.optimistic_timer_value)
        tray._start_timer_countdown.assert_called_once_with(3, 120)

    def test_timer_countdown_uses_reported_remaining_minutes(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.root = Mock()
        tray.root.state.return_value = "withdrawn"
        tray.timer_deadline_label = Mock()
        tray.timer_buttons = {1: Mock()}
        tray.timer_countdown_after = None
        tray.active_timer_value = None
        tray.timer_deadline_monotonic = None
        tray.timer_deadline_datetime = None
        tray.timer_reported_remaining = None
        now = datetime(2026, 12, 16, 19, 0).astimezone()

        with (
            patch("main.time.time", return_value=now.timestamp()),
            patch("main.time.monotonic", return_value=100.0),
        ):
            tray._start_timer_countdown(1, remaining_minutes=29)

        expected_deadline = datetime.fromtimestamp(
            now.timestamp() + 29 * 60
        ).astimezone()
        tray.timer_deadline_label.configure.assert_called_once_with(
            text=f"{expected_deadline:%H:%M}\n{translate('ES', 'timer_minutes', minutes=29)}"
        )
        tray.timer_buttons[1].configure.assert_called_once_with(
            text=f"29 {translate('ES', 'minute_short')}"
        )

    def test_timer_remaining_uses_model_specific_status_fields(self) -> None:
        self.assertEqual(timer_remaining_minutes({"D03211": 22}), 22)
        self.assertEqual(timer_remaining_minutes({"D0313B": 41}), 41)
        self.assertEqual(
            timer_remaining_minutes({"D03211": 47, "D0313B": 20}),
            47,
        )
        self.assertIsNone(timer_remaining_minutes({"D03110": 1}))

    def test_light_modes_map_to_power_and_ambient_submode(self) -> None:
        self.assertEqual(light_mode_controls(0), {"D03135": 0})
        self.assertEqual(light_mode_controls(1), {"D03135": 2, "D03137": 1})
        self.assertEqual(light_mode_controls(4), {"D03135": 2, "D03137": 4})
        with self.assertRaises(ValueError):
            light_mode_controls(5)

    def test_brightness_change_restores_selected_ambient_mode(self) -> None:
        self.assertEqual(
            brightness_controls(123, 1),
            {"D03105": 123, "D03135": 2, "D03137": 1},
        )
        self.assertEqual(
            brightness_controls(123, 0),
            {"D03105": 123, "D03135": 0},
        )
        self.assertEqual(
            brightness_controls(0, 3),
            {"D03105": 0, "D03135": 0},
        )
        self.assertEqual(brightness_controls(115, 3)["D03105"], 115)
        self.assertEqual(brightness_controls(101, 2)["D03105"], 101)
        with self.assertRaises(ValueError):
            brightness_controls(123, 5)

    def test_brightness_restores_last_light_mode_from_device_state(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.status = {"D03135": 0, "D03137": 1}
        tray.last_light_mode = None
        tray._apply = Mock()

        tray._set_brightness(123)

        tray._apply.assert_called_once_with(
            {"D03105": 123, "D03135": 2, "D03137": 1}
        )

    def test_selected_light_off_stays_off_when_brightness_changes(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.status = {"D03137": 1}
        tray.last_light_mode = 0
        tray._apply = Mock()

        tray._set_brightness(115)

        tray._apply.assert_called_once_with({"D03105": 115, "D03135": 0})

    def test_selecting_light_tone_after_brightness_off_restores_level(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.host = "192.168.1.128"
        tray.status_host = tray.host
        tray.status = {"D03105": 0}
        tray.last_light_mode = 0
        tray.last_brightness = 123
        tray._apply = Mock()

        tray._select_light_mode(3)

        tray._apply.assert_called_once_with(
            {"D03105": 123, "D03135": 2, "D03137": 3}
        )

    def test_light_text_animation_blends_colors(self) -> None:
        self.assertEqual(blend_hex("#000000", "#FFFFFF", 0.5), "#808080")

    def test_refresh_interval_is_loaded_from_saved_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "host": "192.168.1.128",
                        "refresh_interval": 5,
                        "language": "FR",
                        "logging": False,
                    }
                ),
                encoding="utf-8",
            )
            with patch("main.CONFIG_FILE", config):
                self.assertEqual(
                    PhilipsAirTray.__new__(PhilipsAirTray)._load_config(),
                    ("192.168.1.128", 5, "FR", False, None),
                )

    def test_existing_config_defaults_to_spanish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(
                json.dumps({"host": "192.168.1.128", "refresh_interval": 5}),
                encoding="utf-8",
            )
            with patch("main.CONFIG_FILE", config):
                self.assertEqual(
                    PhilipsAirTray.__new__(PhilipsAirTray)._load_config(),
                    ("192.168.1.128", 5, "ES", False, None),
                )

    def test_selected_language_is_saved_with_device_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "config.json"
            tray = PhilipsAirTray.__new__(PhilipsAirTray)
            tray.language_code = "ES"
            with (
                patch("main.CONFIG_DIR", config_dir),
                patch("main.CONFIG_FILE", config_file),
            ):
                tray._save_config("192.168.1.128", 5, "JA")

            self.assertEqual(
                json.loads(config_file.read_text(encoding="utf-8")),
                {
                    "host": "192.168.1.128",
                    "refresh_interval": 5,
                    "language": "JA",
                    "logging": False,
                },
            )

    def test_logging_option_is_saved_and_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "config.json"
            tray = PhilipsAirTray.__new__(PhilipsAirTray)
            tray.language_code = "ES"
            tray.logging_enabled = False
            with (
                patch("main.CONFIG_DIR", config_dir),
                patch("main.CONFIG_FILE", config_file),
            ):
                tray._save_config("192.168.1.128", 5)
                self.assertEqual(
                    PhilipsAirTray.__new__(PhilipsAirTray)._load_config(),
                    ("192.168.1.128", 5, "ES", False, None),
                )
                self.assertFalse(json.loads(config_file.read_text())["logging"])

    def test_logging_option_defaults_to_disabled_for_existing_configs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({"host": "192.168.1.128"}), encoding="utf-8")
            with patch("main.CONFIG_FILE", config):
                self.assertFalse(configured_logging_enabled())

            config.write_text(
                json.dumps({"host": "192.168.1.128", "logging": False}),
                encoding="utf-8",
            )
            with patch("main.CONFIG_FILE", config):
                self.assertFalse(configured_logging_enabled())

    def test_nudge_ends_with_auto_brightness_and_light_off(self) -> None:
        session = CoAPSession()
        client = type(
            "FakeClient",
            (),
            {"set_control_values": AsyncMock(return_value=True)},
        )()

        asyncio.run(session._write_status_nudge_pair(client))

        self.assertEqual(
            [call.kwargs["data"] for call in client.set_control_values.await_args_list],
            [
                {"D03105": 0},
                {"D03105": 101, "D03135": 0},
            ],
        )

    def test_every_language_has_complete_translations_and_flag_assets(self) -> None:
        format_values = {
            "elapsed": "1",
            "error": "error",
            "keys": "D03102",
            "interval": "5s",
            "minutes": 12,
        }
        for code in LANGUAGE_CODES:
            self.assertEqual(len(TRANSLATIONS[code]), len(TRANSLATION_KEYS), code)
            for key in TRANSLATION_KEYS:
                self.assertTrue(translate(code, key, **format_values).strip(), (code, key))
            flag_path = ASSET_ROOT / "assets" / "flags" / f"{LANGUAGE_FLAGS[code]}.png"
            self.assertTrue(flag_path.is_file(), code)

    def test_absent_sensor_is_not_reported_as_zero(self) -> None:
        self.assertEqual(display_number({}, "D03221"), "—")
        self.assertEqual(display_number({"D03221": 1}, "D03221", " µg/m³"), "1 µg/m³")

    def test_power_toggle_can_turn_on_without_status_data(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.status = None
        tray.status_host = None
        tray.host = "192.168.1.128"
        tray.pending_controls = {}
        tray.optimistic_controls = {}
        tray._apply = Mock()

        tray._toggle("D03102")

        tray._apply.assert_called_once_with({"D03102": 1})

    def test_power_write_does_not_require_status_data(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.status = None
        tray.status_host = None
        tray.host = "192.168.1.128"
        tray.refresh_in_flight = False
        tray.pending_writes = 0
        tray.pending_controls = {}
        tray.optimistic_controls = {}
        tray._render_status = Mock()
        tray._set_message = Mock()
        tray._submit = Mock()

        self.assertTrue(tray._apply({"D03102": 1}))

        tray._submit.assert_called_once_with(
            "write",
            "192.168.1.128",
            ANY,
            {"D03102": 1},
        )

    def test_sensor_metrics_are_peer_sections_without_an_outer_card(self) -> None:
        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.content = object()
        tray.icons = {"drop": object(), "weather_haze": object()}
        tray.sensor_labels = {}
        tray.sensor_title_labels = {}
        frames = [Mock() for _ in range(4)]

        with (
            patch("main.ctk.CTkFrame", side_effect=frames) as frame_factory,
            patch("main.ctk.CTkLabel"),
            patch("main.ctk.CTkFont"),
        ):
            tray._build_sensor_card()

        self.assertEqual(frame_factory.call_count, 4)
        frames[0].pack.assert_called_once_with(fill="x", padx=14, pady=(8, 11))
        for section in frames[1:]:
            section.pack.assert_called_once_with(
                side="left",
                fill="both",
                expand=True,
                padx=3,
            )

    def test_status_read_uses_one_shot_request_and_closes_client(self) -> None:
        client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(return_value={"modelid": "AC3210/10"}),
                "get_status": AsyncMock(return_value=({"D03221": 2}, 60)),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(return_value=client)

        with patch("main.CoAPClient.create", new=create):
            status = asyncio.run(read_device("192.168.1.128"))

        self.assertEqual(status, {"D03221": 2})
        create.assert_awaited_once_with(host="192.168.1.128")
        client.get_status.assert_awaited_once_with(observe=False)
        client.shutdown.assert_awaited_once()

    def test_status_read_uses_11_second_timeout_for_each_attempt(self) -> None:
        first_client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(return_value={"modelid": "AC3210/10"}),
                "get_status": AsyncMock(side_effect=TimeoutError),
                "shutdown": AsyncMock(),
            },
        )()
        second_client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(return_value={"modelid": "AC3210/10"}),
                "get_status": AsyncMock(return_value=({"D0310D": 1}, 60)),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(side_effect=[first_client, second_client])
        session = CoAPSession()
        timeout_values = []
        original_timeout = asyncio.timeout

        def capture_timeout(seconds):
            timeout_values.append(seconds)
            return original_timeout(seconds)

        async def read_twice():
            first = await session.read_status("192.168.1.128")
            second = await session.read_status("192.168.1.128")
            await session.close()
            return first, second

        with (
            patch("main.CoAPClient.create", new=create),
            patch("main.STATUS_RETRY_DELAY_SECONDS", 0),
            patch("main.asyncio.timeout", side_effect=capture_timeout),
        ):
            first_status, second_status = asyncio.run(read_twice())

        self.assertEqual(first_status, {"D0310D": 1})
        self.assertEqual(second_status, {"D0310D": 1})
        self.assertEqual(create.await_count, 2)
        self.assertEqual(timeout_values, [5, 11, 5, 11, 11])
        first_client.shutdown.assert_awaited_once()
        second_client.shutdown.assert_awaited_once()

    def test_status_read_retries_after_unreadable_payload(self) -> None:
        first_client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(return_value={"modelid": "AC3210/10"}),
                "get_status": AsyncMock(side_effect=ValueError("bad ciphertext")),
                "shutdown": AsyncMock(),
            },
        )()
        second_client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(return_value={"modelid": "AC3210/10"}),
                "get_status": AsyncMock(return_value=({"D03221": 2}, 60)),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(side_effect=[first_client, second_client])

        with (
            patch("main.CoAPClient.create", new=create),
            patch("main.STATUS_RETRY_DELAY_SECONDS", 0),
        ):
            status = asyncio.run(read_device("192.168.1.128"))

        self.assertEqual(status, {"D03221": 2})
        self.assertEqual(create.await_count, 2)
        first_client.shutdown.assert_awaited_once()
        second_client.shutdown.assert_awaited_once()

    def test_status_read_timeout_retries_and_stays_bounded(self) -> None:
        async def wait_forever(**_kwargs):
            await asyncio.Event().wait()

        clients = [
            type(
                "FakeClient",
                (),
                {
                    "get_device_info": AsyncMock(
                        return_value={"modelid": "AC3210/10"}
                    ),
                    "get_status": AsyncMock(side_effect=wait_forever),
                    "shutdown": AsyncMock(),
                },
            )()
            for _ in range(2)
        ]
        create = AsyncMock(side_effect=clients)
        started = time.monotonic()

        with (
            patch("main.CoAPClient.create", new=create),
            patch("main.STATUS_READ_TIMEOUT_SECONDS", 0.1),
            patch("main.STATUS_RETRY_DELAY_SECONDS", 0),
        ):
            with self.assertLogs(
                "Philips 3220/10 AIR Control GUI", level="INFO"
            ) as captured_logs:
                with self.assertRaises(TimeoutError):
                    asyncio.run(read_device("192.168.1.128"))

        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(create.await_count, 2)
        captured_output = "\n".join(captured_logs.output)
        self.assertIn("Status read attempt 2/2 failed", captured_output)
        self.assertIn("CoAP status request started", captured_output)
        self.assertNotIn("192.168.1.128", captured_output)
        for client in clients:
            client.shutdown.assert_awaited_once()

    def test_device_session_reuses_client_across_reads_and_writes(self) -> None:
        client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(
                    return_value={"modelid": "AC3210/10"}
                ),
                "get_status": AsyncMock(return_value=({"D03221": 2}, 60)),
                "set_control_values": AsyncMock(return_value=True),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(return_value=client)
        session = CoAPSession()

        async def operations():
            first = await session.read_status("192.168.1.128")
            await session.write_controls("192.168.1.128", {"D03102": 1})
            second = await session.read_status("192.168.1.128")
            await session.close()
            return first, second

        with patch("main.CoAPClient.create", new=create):
            first, second = asyncio.run(operations())

        self.assertEqual(first, {"D03221": 2})
        self.assertEqual(second, {"D03221": 2})
        create.assert_awaited_once_with(host="192.168.1.128")
        self.assertEqual(client.get_status.await_count, 2)
        client.set_control_values.assert_awaited_once_with(data={"D03102": 1})
        client.shutdown.assert_awaited_once()

    def test_push_only_device_retries_nudge_and_keeps_observation(self) -> None:
        push_ready = asyncio.Event()
        write_values = []

        async def observe_status(_client, *, renew_interval):
            self.assertEqual(renew_interval, 1800)
            await push_ready.wait()
            yield {"D03105": 0, "D03221": 2}
            await asyncio.Event().wait()

        async def set_control_values(*, data, **_kwargs):
            write_values.append(data.copy())
            if len(write_values) == 4:
                push_ready.set()
            return True

        client = type(
            "FakeClient",
            (),
            {
                "get_device_info": AsyncMock(
                    return_value={"modelid": "AC3220/10"}
                ),
                "get_status": AsyncMock(
                    side_effect=AssertionError("Push-only device must not use GET")
                ),
                "observe_status": observe_status,
                "set_control_values": AsyncMock(side_effect=set_control_values),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(return_value=client)
        session = CoAPSession()

        async def operations():
            first = await session.read_status("192.168.1.128")
            second = await session.read_status("192.168.1.128")
            await session.close()
            return first, second

        with (
            patch("main.CoAPClient.create", new=create),
            patch("main.STATUS_NUDGE_REGISTER_DELAY_SECONDS", 0),
            patch("main.STATUS_NUDGE_WAIT_TIMEOUT_SECONDS", 0.1),
            patch("main.STATUS_NUDGE_WRITE_TIMEOUT_SECONDS", 0.1),
        ):
            first, second = asyncio.run(operations())

        self.assertEqual(
            first,
            {"D03105": 101, "D03135": 0, "D03221": 2},
        )
        self.assertEqual(second, first)
        self.assertEqual(
            write_values,
            [
                {"D03105": 0},
                {"D03105": 101, "D03135": 0},
                {"D03105": 0},
                {"D03105": 101, "D03135": 0},
            ],
        )
        create.assert_awaited_once_with(host="192.168.1.128")
        client.get_status.assert_not_awaited()
        self.assertEqual(client.set_control_values.await_count, 4)
        client.shutdown.assert_awaited_once()

    def test_device_session_reconnects_after_idle_timeout(self) -> None:
        def fake_client():
            return type(
                "FakeClient",
                (),
                {
                    "get_device_info": AsyncMock(
                        return_value={"modelid": "AC3210/10"}
                    ),
                    "get_status": AsyncMock(return_value=({"D03221": 2}, 60)),
                    "shutdown": AsyncMock(),
                },
            )()

        first_client = fake_client()
        second_client = fake_client()
        create = AsyncMock(side_effect=[first_client, second_client])
        session = CoAPSession()

        async def operations():
            first = await session.read_status("192.168.1.128")
            session.last_used_at = (
                time.monotonic() - COAP_SESSION_IDLE_TIMEOUT_SECONDS - 1
            )
            second = await session.read_status("192.168.1.128")
            await session.close()
            return first, second

        with patch("main.CoAPClient.create", new=create):
            first, second = asyncio.run(operations())

        self.assertEqual(first, {"D03221": 2})
        self.assertEqual(second, {"D03221": 2})
        self.assertEqual(create.await_count, 2)
        first_client.shutdown.assert_awaited_once()
        second_client.shutdown.assert_awaited_once()

    def test_background_operations_reuse_event_loop_and_measure_duration(self) -> None:
        import threading

        tray = PhilipsAirTray.__new__(PhilipsAirTray)
        tray.worker_state = threading.local()
        tray.device_session = CoAPSession()

        async def loop_identity():
            return id(asyncio.get_running_loop())

        first = tray._run_operation(loop_identity)
        second = tray._run_operation(loop_identity)

        self.assertIsNone(first.error)
        self.assertIsNone(second.error)
        self.assertEqual(first.value, second.value)
        self.assertGreaterEqual(first.elapsed_seconds, 0)
        tray._close_worker()

    def test_write_ack_does_not_wait_for_a_separate_status_read(self) -> None:
        client = type(
            "FakeClient",
            (),
            {
                "set_control_values": AsyncMock(return_value=True),
                "get_status": AsyncMock(side_effect=AssertionError),
                "shutdown": AsyncMock(),
            },
        )()
        create = AsyncMock(return_value=client)

        with patch("main.CoAPClient.create", new=create):
            result = asyncio.run(write_device("192.168.1.128", {"D03110": 1}))

        self.assertIsNone(result)
        client.set_control_values.assert_awaited_once_with(data={"D03110": 1})
        client.get_status.assert_not_awaited()
        client.shutdown.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()

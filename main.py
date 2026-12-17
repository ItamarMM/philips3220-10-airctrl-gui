from __future__ import annotations

import argparse
import asyncio
import ctypes
import ipaddress
import json
import logging
import math
import os
import queue
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiocoap.error import NetworkError

import customtkinter as ctk
import pystray
from PIL import Image
from philips_airctrl import CoAPClient
from philips_airctrl.coap.encryption import DigestMismatchError

from assets.translations.localization import (
    DEFAULT_LANGUAGE,
    LANGUAGE_CODES,
    LANGUAGE_FLAGS,
    translate,
)


APP_NAME = "Philips 3220/10 AIR Control GUI"
DEFAULT_HOST = "192.168.1.128"
DEFAULT_POLL_INTERVAL_SECONDS = 10
STATUS_READ_TIMEOUT_SECONDS = 11
STATUS_READ_ATTEMPTS = 2
STATUS_RETRY_DELAY_SECONDS = 0.5
COAP_SESSION_IDLE_TIMEOUT_SECONDS = 15
DEVICE_INFO_TIMEOUT_SECONDS = 5
PUSH_ONLY_MODEL_ID = "AC3220/10"
STATUS_NUDGE_KEY = "D03105"
STATUS_NUDGE_TRANSIENT_VALUE = 0
STATUS_NUDGE_RESTING_VALUE = 101
STATUS_NUDGE_LIGHT_KEY = "D03135"
STATUS_NUDGE_LIGHT_OFF_VALUE = 0
STATUS_NUDGE_REGISTER_DELAY_SECONDS = 2
STATUS_NUDGE_WRITE_TIMEOUT_SECONDS = 5
STATUS_NUDGE_WAIT_TIMEOUT_SECONDS = 11
STATUS_OBSERVATION_RENEW_INTERVAL_SECONDS = 1800
DEFAULT_FILE_LOGGING_ENABLED = False
POLL_INTERVAL_OPTIONS = (
    (1, "1s"),
    (5, "5s"),
    (10, "10s"),
    (20, "20s"),
    (30, "30s"),
    (40, "40s"),
    (50, "50s"),
    (60, "60s"),
    (0, "Apagado"),
)
CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "philips3220-10-airctrl-gui"
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "philips3220-10-airctrl-gui.log"
ASSET_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
LOGGER = logging.getLogger(APP_NAME)
ICON_NAMES = (
    "arrow_sync",
    "brightness_high",
    "broom",
    "clock",
    "drop",
    "filter",
    "lightbulb",
    "lock_closed",
    "options",
    "power",
    "sparkles",
    "weather_haze",
)

COLORS = {
    "background": "#0B1220",
    "surface": "#111B2B",
    "card": "#182438",
    "card_alt": "#202F46",
    "blue": "#4C86F7",
    "blue_hover": "#3A72DF",
    "green": "#63D58A",
    "red": "#FF7777",
    "text": "#F3F6FC",
    "muted": "#9BAAC0",
    "track": "#33445E",
}

MODE_OPTIONS = {
    "Automático": 0,
    "Sueño": 17,
    "Medio": 19,
    "Turbo": 18,
}

FAN_SPEED_OPTIONS = {str(speed): speed for speed in range(1, 6)}

FUNCTION_OPTIONS = {
    "Ventilador": 1,
    "Purificador": 2,
}

TIMER_BUTTON_OPTIONS = [
    (0, "Apagado"),
    *((hours + 1, f"{hours} h") for hours in range(1, 13)),
]
TIMER_STATUS_VALUES = frozenset(range(14))
TIMER_REMAINING_STATUS_FIELDS = ("D03211", "D0313B")
POST_WRITE_REFRESH_DELAY_MS = 500

BRIGHTNESS_OPTIONS = {
    "Auto": 101,
    "Alto": 123,
    "Bajo": 115,
    "Apagado": 0,
}

LIGHT_MODE_OPTIONS = {
    "Apagado": 0,
    "Cálido": 1,
    "Amanecer": 2,
    "Calma": 3,
    "Respiración": 4,
}

LIGHT_TEXT_COLORS = {
    0: COLORS["muted"],
    1: "#FFE18A",
    2: "#FF9F43",
    3: COLORS["text"],
    4: "#FFE047",
}


def light_mode_controls(value: int) -> dict[str, int]:
    if type(value) is not int or value not in LIGHT_MODE_OPTIONS.values():
        raise ValueError(f"Modo de luz no válido: {value}")
    if value == 0:
        return {"D03135": 0}
    return {"D03135": 2, "D03137": value}


def brightness_controls(value: int, light_mode: int) -> dict[str, int]:
    if type(value) is not int or value not in BRIGHTNESS_OPTIONS.values():
        raise ValueError(f"Brillo no válido: {value}")
    if type(light_mode) is not int or light_mode not in range(5):
        raise ValueError(f"Modo de luz no válido: {light_mode}")
    if value == BRIGHTNESS_OPTIONS["Apagado"]:
        return {"D03105": 0, "D03135": 0}
    if light_mode == 0:
        return {"D03105": value, "D03135": 0}
    return {"D03105": value, "D03135": 2, "D03137": light_mode}


def blend_hex(start: str, end: str, amount: float) -> str:
    start_rgb = tuple(int(start[index : index + 2], 16) for index in (1, 3, 5))
    end_rgb = tuple(int(end[index : index + 2], 16) for index in (1, 3, 5))
    channels = (
        round(left + (right - left) * amount)
        for left, right in zip(start_rgb, end_rgb)
    )
    return "#" + "".join(f"{channel:02X}" for channel in channels)


def remaining_percent(remaining: Any, total: Any) -> int | None:
    if (
        isinstance(remaining, bool)
        or isinstance(total, bool)
        or not isinstance(remaining, (int, float))
        or not isinstance(total, (int, float))
        or total <= 0
    ):
        return None
    return max(0, min(100, math.ceil(remaining * 100 / total)))


def filter_color(percentage: int | None) -> str:
    if percentage is None:
        return COLORS["muted"]
    if percentage < 20:
        return COLORS["red"]
    if percentage < 50:
        return "#F6B94A"
    return COLORS["green"]


def mode_name(value: Any) -> str:
    return {0: "Automático", 17: "Sueño", 18: "Turbo", 19: "Medio"}.get(
        value, f"Modo {value}" if value is not None else "Sin dato"
    )


def mode_control_options(function_value: Any) -> tuple[str, dict[str, int]]:
    if function_value == FUNCTION_OPTIONS["Ventilador"]:
        return "D0310C", FAN_SPEED_OPTIONS
    return "D0310C", MODE_OPTIONS


def displayed_function_value(
    reported_value: Any,
    selected_value: int | None,
) -> Any:
    return selected_value if selected_value is not None else reported_value


def display_number(status: dict[str, Any], key: str, suffix: str = "") -> str:
    value = status.get(key)
    if value is None:
        return "—"
    return f"{value}{suffix}"


def timer_duration(value: int) -> timedelta | None:
    if type(value) is not int or value not in TIMER_STATUS_VALUES:
        raise ValueError(f"Temporizador no válido: {value}")
    if value == 0:
        return None
    if value == 1:
        return timedelta(minutes=30)
    return timedelta(hours=value - 1)


def timer_expiration_time(value: int, now: datetime | None = None) -> datetime | None:
    duration = timer_duration(value)
    if duration is None:
        return None
    now_timestamp = time.time() if now is None else now.timestamp()
    return datetime.fromtimestamp(now_timestamp + duration.total_seconds()).astimezone()


def timer_remaining_minutes(status: dict[str, Any]) -> int | None:
    for key in TIMER_REMAINING_STATUS_FIELDS:
        value = status.get(key)
        if type(value) is int and value >= 0:
            return value
    return None


def timer_hour_grid_position(index: int) -> tuple[int, int]:
    if type(index) is not int or index < 0:
        raise ValueError(f"Índice de temporizador no válido: {index}")
    return index // 6, 1 + index % 6


def timer_status_confirms(
    value: int,
    status: dict[str, Any],
    previous_remaining: int | None,
) -> bool:
    if status.get("D03110") != value:
        return False
    if value == 0:
        return True

    remaining = timer_remaining_minutes(status)
    duration = timer_duration(value)
    return (
        remaining is not None
        and duration is not None
        and remaining <= duration.total_seconds() // 60
        and (previous_remaining is None or remaining != previous_remaining)
    )


def build_icon_image(size: int = 64) -> Image.Image:
    with Image.open(
        ASSET_ROOT / "assets" / "philips3220-10-airctrl-gui.png"
    ) as icon:
        return icon.convert("RGBA").resize(
            (size, size),
            Image.Resampling.LANCZOS,
        )


class CoAPSession:
    def __init__(self) -> None:
        self.host: str | None = None
        self.client: CoAPClient | None = None
        self.last_used_at: float | None = None
        self.device_model: str | None = None
        self.device_info_loaded = False
        self.observer_task: asyncio.Task[None] | None = None
        self.first_push: asyncio.Future[dict[str, Any]] | None = None
        self.latest_status: dict[str, Any] | None = None

    async def _client_for(self, host: str) -> CoAPClient:
        observer_running = (
            self.observer_task is not None and not self.observer_task.done()
        )
        if (
            self.client is not None
            and self.host == host
            and (
                observer_running
                or (
                    self.last_used_at is not None
                    and time.monotonic() - self.last_used_at
                    < COAP_SESSION_IDLE_TIMEOUT_SECONDS
                )
            )
        ):
            return self.client
        if self.host is not None and self.host != host:
            self.device_model = None
        await self.close()
        sync_started = time.monotonic()
        LOGGER.info("CoAP session synchronization started")
        self.client = await CoAPClient.create(host=host)
        self.host = host
        LOGGER.info(
            "CoAP session synchronization succeeded in %.3f s",
            time.monotonic() - sync_started,
        )
        return self.client

    async def _identify_device(self, client: CoAPClient) -> None:
        if self.device_info_loaded:
            return
        self.device_info_loaded = True
        try:
            async with asyncio.timeout(DEVICE_INFO_TIMEOUT_SECONDS):
                device_info = await client.get_device_info()
        except (TimeoutError, NetworkError, ValueError) as error:
            LOGGER.warning(
                "Device identification failed (%s)",
                type(error).__name__,
            )
        else:
            self.device_model = device_info.get("modelid")
            LOGGER.info(
                "Purifier model identified: %s",
                self.device_model or "unknown",
            )

    async def read_status(self, host: str) -> dict[str, Any]:
        client = await self._client_for(host)
        await self._identify_device(client)
        if self.device_model == PUSH_ONLY_MODEL_ID:
            return await self._read_push_only_status(host, client)

        for attempt in range(STATUS_READ_ATTEMPTS):
            attempt_started = time.monotonic()
            LOGGER.info(
                "Status read attempt %d/%d started (timeout %d s)",
                attempt + 1,
                STATUS_READ_ATTEMPTS,
                STATUS_READ_TIMEOUT_SECONDS,
            )
            try:
                async with asyncio.timeout(STATUS_READ_TIMEOUT_SECONDS):
                    request_started = time.monotonic()
                    LOGGER.info("CoAP status request started")
                    status, _max_age = await client.get_status(observe=False)
                    LOGGER.info(
                        "CoAP status request succeeded in %.3f s",
                        time.monotonic() - request_started,
                    )
                    self.last_used_at = time.monotonic()
                    LOGGER.info(
                        "Status read attempt %d/%d succeeded in %.3f s",
                        attempt + 1,
                        STATUS_READ_ATTEMPTS,
                        time.monotonic() - attempt_started,
                    )
                    return status
            except (TimeoutError, NetworkError, DigestMismatchError, ValueError) as error:
                LOGGER.warning(
                    "Status read attempt %d/%d failed in %.3f s (%s)",
                    attempt + 1,
                    STATUS_READ_ATTEMPTS,
                    time.monotonic() - attempt_started,
                    type(error).__name__,
                )
                await self.close()
                if attempt + 1 == STATUS_READ_ATTEMPTS:
                    raise
                await asyncio.sleep(STATUS_RETRY_DELAY_SECONDS)
                client = await self._client_for(host)
                await self._identify_device(client)
                if self.device_model == PUSH_ONLY_MODEL_ID:
                    return await self._read_push_only_status(host, client)
            except Exception as error:
                LOGGER.error(
                    "Status read attempt %d/%d failed in %.3f s (%s)",
                    attempt + 1,
                    STATUS_READ_ATTEMPTS,
                    time.monotonic() - attempt_started,
                    type(error).__name__,
                )
                await self.close()
                raise
        raise RuntimeError("No se pudo leer el estado del purificador.")

    async def _collect_status_pushes(
        self,
        client: CoAPClient,
        first_push: asyncio.Future[dict[str, Any]],
    ) -> None:
        try:
            async for status in client.observe_status(
                renew_interval=STATUS_OBSERVATION_RENEW_INTERVAL_SECONDS
            ):
                self.latest_status = status
                self.last_used_at = time.monotonic()
                if not first_push.done():
                    first_push.set_result(status)
                LOGGER.info("CoAP status push received")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            LOGGER.warning(
                "CoAP status observation ended (%s)",
                type(error).__name__,
            )
            if not first_push.done():
                first_push.set_exception(error)
        else:
            if not first_push.done():
                first_push.set_exception(
                    RuntimeError("La observación terminó antes de recibir estado.")
                )

    async def _write_status_nudge(
        self,
        client: CoAPClient,
        values: dict[str, int],
    ) -> None:
        async with asyncio.timeout(STATUS_NUDGE_WRITE_TIMEOUT_SECONDS):
            result = await client.set_control_values(
                data=values,
                retry_count=0,
                resync=False,
            )
        if result is not True:
            raise RuntimeError("El purificador no confirmó el nudge de estado.")

    async def _write_status_nudge_pair(self, client: CoAPClient) -> None:
        resting_controls = {
            STATUS_NUDGE_KEY: STATUS_NUDGE_RESTING_VALUE,
            STATUS_NUDGE_LIGHT_KEY: STATUS_NUDGE_LIGHT_OFF_VALUE,
        }
        try:
            await self._write_status_nudge(
                client,
                {STATUS_NUDGE_KEY: STATUS_NUDGE_TRANSIENT_VALUE},
            )
            await self._write_status_nudge(client, resting_controls)
        except Exception:
            try:
                await asyncio.shield(
                    self._write_status_nudge(
                        client,
                        resting_controls,
                    )
                )
            except Exception as restore_error:
                LOGGER.error(
                    "Could not restore display backlight after nudge (%s)",
                    type(restore_error).__name__,
                )
            raise

    async def _nudge_status(self, client: CoAPClient) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        first_push: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.first_push = first_push
        self.latest_status = None
        self.observer_task = asyncio.create_task(
            self._collect_status_pushes(client, first_push)
        )
        try:
            await asyncio.sleep(STATUS_NUDGE_REGISTER_DELAY_SECONDS)
            for attempt in range(1, 3):
                LOGGER.info(
                    "Sending display-backlight status nudge %d/2",
                    attempt,
                )
                await self._write_status_nudge_pair(client)
                try:
                    status = await asyncio.wait_for(
                        asyncio.shield(first_push),
                        timeout=STATUS_NUDGE_WAIT_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    if attempt == 2:
                        raise
                    LOGGER.warning(
                        "No status push after nudge %d/2; retrying on same session",
                        attempt,
                    )
                    if self.observer_task is not None and self.observer_task.done():
                        first_push = loop.create_future()
                        self.first_push = first_push
                        self.observer_task = asyncio.create_task(
                            self._collect_status_pushes(client, first_push)
                        )
                        await asyncio.sleep(STATUS_NUDGE_REGISTER_DELAY_SECONDS)
                else:
                    status = {
                        **status,
                        STATUS_NUDGE_KEY: STATUS_NUDGE_RESTING_VALUE,
                        STATUS_NUDGE_LIGHT_KEY: STATUS_NUDGE_LIGHT_OFF_VALUE,
                    }
                    self.latest_status = status
                    self.last_used_at = time.monotonic()
                    return status
        except Exception:
            await self.close()
            raise
        raise RuntimeError("No se pudo obtener el estado tras los nudges.")

    async def _read_push_only_status(
        self,
        host: str,
        client: CoAPClient,
    ) -> dict[str, Any]:
        if self.observer_task is None:
            LOGGER.info("Starting push-only status observation")
            return await self._nudge_status(client)
        if self.observer_task.done():
            await self.close()
            client = await self._client_for(host)
            await self._identify_device(client)
            if self.device_model == PUSH_ONLY_MODEL_ID:
                LOGGER.info("Restarting push-only status observation")
                return await self._nudge_status(client)
            return await self.read_status(host)

        await asyncio.sleep(0)
        if self.latest_status is not None:
            return dict(self.latest_status)
        if self.first_push is None:
            raise RuntimeError("La observación no tiene una espera inicial de estado.")
        return await asyncio.wait_for(
            asyncio.shield(self.first_push),
            timeout=STATUS_NUDGE_WAIT_TIMEOUT_SECONDS,
        )

    async def write_controls(self, host: str, values: dict[str, int]) -> None:
        try:
            async with asyncio.timeout(20):
                client = await self._client_for(host)
                result = await client.set_control_values(data=values)
                if result is not True:
                    raise RuntimeError("El purificador no confirmó el cambio.")
                self.last_used_at = time.monotonic()
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        client, self.client = self.client, None
        observer_task, self.observer_task = self.observer_task, None
        self.first_push = None
        self.latest_status = None
        self.host = None
        self.last_used_at = None
        self.device_model = None
        self.device_info_loaded = False
        if observer_task is not None and not observer_task.done():
            observer_task.cancel()
            try:
                await observer_task
            except asyncio.CancelledError:
                pass
        if client is not None:
            await client.shutdown()


async def read_device(host: str) -> dict[str, Any]:
    session = CoAPSession()
    try:
        return await session.read_status(host)
    finally:
        await session.close()


async def write_device(host: str, values: dict[str, int]) -> None:
    session = CoAPSession()
    try:
        await session.write_controls(host, values)
    finally:
        await session.close()


@dataclass(frozen=True)
class OperationExecution:
    value: Any
    error: Exception | None
    elapsed_seconds: float


class PhilipsAirTray:
    def __init__(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title(APP_NAME)
        self.root.geometry("560x610")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(fg_color=COLORS["background"])
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.root.bind("<Escape>", lambda _event: self.hide_window())
        self.root.bind(
            "<FocusOut>",
            lambda _event: self.root.after(150, self._hide_if_focus_lost),
        )

        self.results: queue.Queue[
            tuple[str, str, Any, str, dict[str, int], float]
        ] = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="airctrl")
        self.power_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="airctrl-power",
        )
        self.worker_state = threading.local()
        self.worker_futures: set[Future[Any]] = set()
        self.device_session = CoAPSession()
        self.power_session = CoAPSession()
        self.closing = False
        self.refresh_in_flight = False
        self.refresh_requested = False
        self.pending_writes = 0
        self.pending_controls: dict[str, int] = {}
        self.optimistic_controls: dict[str, int] = {}
        self.pending_timer_value: int | None = None
        self.pending_timer_remaining: int | None = None
        self.optimistic_timer_value: int | None = None
        self.timer_remaining_before_write: int | None = None
        self.active_timer_value: int | None = None
        self.timer_deadline_monotonic: float | None = None
        self.timer_deadline_datetime: datetime | None = None
        self.timer_reported_remaining: int | None = None
        self.timer_countdown_after: str | None = None
        self.status: dict[str, Any] | None = None
        self.status_host: str | None = None
        self.selected_function: int | None = None
        self.next_poll: str | None = None
        self.light_animation_after: str | None = None
        self.light_animation_phase = 0.0
        self.current_light_mode: int | None = None
        self.last_light_mode: int | None = None
        self.last_brightness: int = BRIGHTNESS_OPTIONS["Auto"]
        self.icons: dict[str, ctk.CTkImage] = {}
        for name in ICON_NAMES:
            icon = Image.open(
                ASSET_ROOT / "assets" / "icons" / f"{name}.png"
            ).convert("RGBA")
            self.icons[name] = ctk.CTkImage(
                light_image=icon,
                dark_image=icon,
                size=(18, 18),
            )
        self.toggle_buttons: dict[str, ctk.CTkButton] = {}
        self.capability_widgets: dict[str, list[Any]] = {}
        self.mode_buttons: dict[int, ctk.CTkButton] = {}
        self.mode_button_rows: dict[str, ctk.CTkFrame] = {}
        self.mode_button_sets: dict[str, dict[int, ctk.CTkButton]] = {}
        self.mode_row: ctk.CTkFrame | None = None
        self.mode_layout_key: tuple[str, tuple[tuple[str, int], ...]] | None = None
        self.mode_visual_state: tuple[Any, bool] | None = None
        self.function_buttons: dict[int, ctk.CTkButton] = {}
        self.light_mode_buttons: dict[int, ctk.CTkButton] = {}
        self.brightness_buttons: dict[int, ctk.CTkButton] = {}
        self.timer_buttons: dict[int, ctk.CTkButton] = {}
        self.timer_button_labels: dict[int, str] = {}
        self.interval_buttons: dict[int, ctk.CTkButton] = {}
        (
            self.host,
            self.poll_interval_seconds,
            self.language_code,
            self.logging_enabled,
            self.config_error,
        ) = self._load_config()
        self.flag_images = self._load_flag_images()
        self.sensor_labels: dict[str, ctk.CTkLabel] = {}
        self.filter_bars: dict[str, ctk.CTkProgressBar] = {}
        self.filter_labels: dict[str, ctk.CTkLabel] = {}
        self.sensor_title_labels: dict[str, ctk.CTkLabel] = {}
        self.filter_title_labels: dict[str, ctk.CTkLabel] = {}
        self.language_menu: ctk.CTkScrollableFrame | None = None
        self.connection_status: tuple[str, dict[str, Any]] = (
            "status_not_connected",
            {},
        )
        self.last_message: tuple[
            str,
            dict[str, Any],
            bool,
            tuple[str, dict[str, Any]] | None,
        ] | None = None

        self._build_ui()
        self._create_tray_icon()
        self.root.after(100, self._drain_results)
        self.root.withdraw()
        if self.config_error:
            key, values = self.config_error
            self._set_message(key, is_error=True, **values)

    def _load_flag_images(self) -> dict[str, ctk.CTkImage]:
        images = {}
        for code, filename in LANGUAGE_FLAGS.items():
            image = Image.open(
                ASSET_ROOT / "assets" / "flags" / f"{filename}.png"
            ).convert("RGBA")
            bounds = image.getchannel("A").getbbox()
            if bounds is not None:
                image = image.crop(bounds)
            images[code] = ctk.CTkImage(
                light_image=image,
                dark_image=image,
                size=(20, 14),
            )
        return images

    def _t(self, key: str, **values: Any) -> str:
        language = getattr(self, "language_code", DEFAULT_LANGUAGE)
        return translate(language, key, **values)

    def _font(self, size: int, weight: str = "normal") -> ctk.CTkFont:
        language = getattr(self, "language_code", DEFAULT_LANGUAGE)
        family = {
            "JA": "Yu Gothic UI",
            "KO": "Malgun Gothic",
            "TH": "Leelawadee UI",
            "ZH-HANS": "Microsoft YaHei UI",
            "ZH-HANT": "Microsoft JhengHei UI",
        }.get(language, "Segoe UI")
        return ctk.CTkFont(family=family, size=size, weight=weight)

    def _load_config(
        self,
    ) -> tuple[str, int, str, bool, tuple[str, dict[str, Any]] | None]:
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return (
                DEFAULT_HOST,
                DEFAULT_POLL_INTERVAL_SECONDS,
                DEFAULT_LANGUAGE,
                DEFAULT_FILE_LOGGING_ENABLED,
                None,
            )
        except (OSError, json.JSONDecodeError) as error:
            return (
                DEFAULT_HOST,
                DEFAULT_POLL_INTERVAL_SECONDS,
                DEFAULT_LANGUAGE,
                DEFAULT_FILE_LOGGING_ENABLED,
                ("config_read_error", {"error": str(error)}),
            )

        logging_enabled = (
            data.get("logging", DEFAULT_FILE_LOGGING_ENABLED)
            if isinstance(data, dict)
            else DEFAULT_FILE_LOGGING_ENABLED
        )
        if not isinstance(logging_enabled, bool):
            LOGGER.warning("Invalid configured logging option; disabling file logging")
            logging_enabled = DEFAULT_FILE_LOGGING_ENABLED

        host = data.get("host", DEFAULT_HOST) if isinstance(data, dict) else DEFAULT_HOST
        language = (
            data.get("language", DEFAULT_LANGUAGE)
            if isinstance(data, dict)
            else DEFAULT_LANGUAGE
        )
        if not isinstance(language, str) or language not in LANGUAGE_CODES:
            LOGGER.warning("Unsupported configured language; using %s", DEFAULT_LANGUAGE)
            language = DEFAULT_LANGUAGE
        try:
            ipaddress.ip_address(host)
        except (ValueError, TypeError):
            return (
                DEFAULT_HOST,
                DEFAULT_POLL_INTERVAL_SECONDS,
                language,
                logging_enabled,
                ("invalid_saved_ip", {}),
            )
        interval = (
            data.get("refresh_interval", DEFAULT_POLL_INTERVAL_SECONDS)
            if isinstance(data, dict)
            else DEFAULT_POLL_INTERVAL_SECONDS
        )
        allowed_intervals = {value for value, _label in POLL_INTERVAL_OPTIONS}
        if (
            isinstance(interval, bool)
            or not isinstance(interval, int)
            or interval not in allowed_intervals
        ):
            return (
                host,
                DEFAULT_POLL_INTERVAL_SECONDS,
                language,
                logging_enabled,
                ("invalid_interval", {}),
            )
        return host, interval, language, logging_enabled, None

    def _save_config(
        self,
        host: str,
        interval: int,
        language: str | None = None,
    ) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(
            json.dumps(
                {
                    "host": host,
                    "refresh_interval": interval,
                    "language": language or self.language_code,
                    "logging": getattr(
                        self,
                        "logging_enabled",
                        DEFAULT_FILE_LOGGING_ENABLED,
                    ),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def _build_ui(self) -> None:
        header = ctk.CTkFrame(self.root, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 0))
        title_block = ctk.CTkFrame(header, fg_color="transparent")
        title_block.pack(side="left", fill="x", expand=True)
        self.device_name = ctk.CTkLabel(
            title_block,
            text=APP_NAME,
            font=self._font(size=14, weight="bold"),
            text_color=COLORS["text"],
            anchor="w",
        )
        self.device_name.pack(side="left")
        self.device_model = ctk.CTkLabel(
            title_block,
            text=self._t("model"),
            font=self._font(size=11),
            text_color=COLORS["muted"],
            anchor="w",
        )
        self.device_model.pack(side="left", padx=(8, 0))

        header_controls = ctk.CTkFrame(header, fg_color="transparent")
        header_controls.pack(side="right", anchor="e")
        self.language_button = ctk.CTkButton(
            header_controls,
            text=f"{self.language_code} ▾",
            image=self.flag_images[self.language_code],
            compound="left",
            width=100,
            height=29,
            corner_radius=8,
            fg_color=COLORS["card_alt"],
            hover_color=COLORS["track"],
            font=self._font(size=10, weight="bold"),
            command=self._toggle_language_menu,
        )
        self.language_button.pack(anchor="e")
        self.connection_badge = ctk.CTkLabel(
            header_controls,
            text="",
            text_color=COLORS["muted"],
            font=self._font(size=10, weight="bold"),
        )
        self.connection_badge.pack(anchor="e", pady=(1, 0))
        self._render_connection_status()

        self._build_refresh_controls()

        self.message_label = ctk.CTkLabel(
            self.root,
            text="",
            text_color=COLORS["muted"],
            font=self._font(size=11),
            anchor="w",
            wraplength=480,
        )

        self.content = ctk.CTkFrame(self.root, fg_color="transparent")
        self.content.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        self._build_sensor_card()
        self._build_control_card()
        self._build_filter_card()
        self._build_connection_card()

    def _build_refresh_controls(self) -> None:
        interval_row = ctk.CTkFrame(self.root, fg_color="transparent")
        interval_row.pack(fill="x", padx=8, pady=(3, 5))
        interval_row.grid_columnconfigure(0, weight=0)
        self.refresh_button = ctk.CTkButton(
            interval_row,
            text="",
            image=self.icons["arrow_sync"],
            width=34,
            height=31,
            corner_radius=15,
            border_width=1,
            border_color="#8DB4FF",
            fg_color=COLORS["blue"],
            hover_color=COLORS["blue_hover"],
            command=self.refresh,
        )
        self.refresh_button.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        for index, (seconds, label) in enumerate(POLL_INTERVAL_OPTIONS, start=1):
            button_label = self._t("off") if seconds == 0 else f"{seconds}s"
            interval_row.grid_columnconfigure(
                index,
                weight=1,
                uniform="refresh_intervals",
            )
            button = ctk.CTkButton(
                interval_row,
                text=button_label,
                width=1,
                height=31,
                corner_radius=6,
                font=self._font(size=9),
                fg_color=(
                    COLORS["blue"]
                    if seconds == self.poll_interval_seconds
                    else COLORS["card_alt"]
                ),
                hover_color=(
                    COLORS["blue_hover"]
                    if seconds == self.poll_interval_seconds
                    else COLORS["track"]
                ),
                command=lambda selected=seconds: self._set_poll_interval(selected),
            )
            button.grid(row=0, column=index, sticky="ew", padx=1)
            self.interval_buttons[seconds] = button

    def _card(self, parent: Any) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=COLORS["surface"],
            corner_radius=15,
            border_width=1,
            border_color="#223149",
        )

    def _build_sensor_card(self) -> None:
        row = ctk.CTkFrame(self.content, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(8, 11))
        for key, title, unit in (
            ("D03221", "pm25", "µg/m³"),
            ("D03120", "allergens", "/12"),
            ("D03125", "humidity", "%"),
        ):
            column = ctk.CTkFrame(row, fg_color=COLORS["card"], corner_radius=11)
            column.pack(side="left", fill="both", expand=True, padx=3)
            title_label = ctk.CTkLabel(
                column,
                text="PM2.5" if title == "pm25" else self._t(title),
                image=(
                    self.icons["drop"]
                    if key == "D03125"
                    else self.icons["weather_haze"]
                ),
                compound="left",
                font=self._font(size=10),
                text_color=COLORS["muted"],
                anchor="w",
            )
            title_label.pack(fill="x", padx=8, pady=(6, 0))
            self.sensor_title_labels[key] = title_label
            label = ctk.CTkLabel(
                column,
                text=f"— {unit}",
                font=self._font(size=18, weight="bold"),
                text_color=COLORS["text"],
                anchor="w",
            )
            label.pack(fill="x", padx=8, pady=(0, 5))
            self.sensor_labels[key] = label

    def _register_capability(self, key: str, *widgets: Any) -> None:
        self.capability_widgets[key] = list(widgets)

    def _build_control_card(self) -> None:
        card = self._card(self.content)
        card.pack(fill="x", padx=3, pady=3)
        switch_grid = ctk.CTkFrame(card, fg_color="transparent")
        switch_grid.pack(fill="x", padx=11, pady=(5, 5))
        for column in range(1, 4):
            switch_grid.grid_columnconfigure(column, weight=1)
        ctk.CTkLabel(switch_grid, image=self.icons["options"], text="").grid(
            row=0, column=0, padx=(0, 8)
        )

        for column, (key, label_key, icon_name) in enumerate(
            (
                ("D03102", "power", "power"),
                ("D03103", "lock", "lock_closed"),
                ("D03180", "auto_plus", "sparkles"),
            )
        ):
            block = ctk.CTkFrame(
                switch_grid,
                fg_color=COLORS["card"],
                corner_radius=13,
            )
            block.grid(row=0, column=column + 1, sticky="nsew", padx=4)
            button = ctk.CTkButton(
                block,
                text=self._t(label_key),
                image=self.icons[icon_name],
                compound="left",
                command=lambda field=key: self._toggle(field),
                height=36,
                corner_radius=10,
                fg_color=COLORS["card_alt"],
                hover_color=COLORS["track"],
                text_color=COLORS["text"],
                font=self._font(size=11, weight="bold"),
            )
            button.pack(fill="x", padx=2, pady=3)
            self.toggle_buttons[key] = button
            self._register_capability(key, button)

        mode_panel = ctk.CTkFrame(card, fg_color=COLORS["card"], corner_radius=12)
        mode_panel.pack(fill="x", padx=11, pady=(0, 5))
        mode_panel.grid_columnconfigure(1, weight=1)
        mode_panel.grid_rowconfigure(0, weight=1)
        ctk.CTkLabel(
            mode_panel,
            image=self.icons["weather_haze"],
            text="",
        ).grid(row=0, column=0, padx=(9, 3), pady=4, sticky="ns")
        mode_row = ctk.CTkFrame(mode_panel, fg_color="transparent")
        mode_row.grid(row=0, column=1, sticky="nsew", padx=(0, 6), pady=3)
        mode_row.grid_columnconfigure(0, weight=1)
        self.mode_row = mode_row
        for layout_name, options in (
            ("purifier", MODE_OPTIONS),
            ("fan", FAN_SPEED_OPTIONS),
        ):
            button_row = ctk.CTkFrame(mode_row, fg_color="transparent")
            button_row.grid(row=0, column=0, sticky="ew")
            buttons: dict[int, ctk.CTkButton] = {}
            for column, (label, value) in enumerate(options.items()):
                button_row.grid_columnconfigure(
                    column,
                    weight=1,
                    uniform=f"{layout_name}_mode_buttons",
                )
                button = ctk.CTkButton(
                    button_row,
                    text=self._mode_option_label(layout_name, value),
                    width=1,
                    height=31,
                    corner_radius=9,
                    font=self._font(size=11),
                    fg_color=COLORS["card_alt"],
                    hover_color=COLORS["track"],
                    command=lambda selected=value: self._apply(
                        {"D0310C": selected}
                    ),
                )
                button.grid(row=0, column=column, sticky="ew", padx=4)
                buttons[value] = button
            self.mode_button_rows[layout_name] = button_row
            self.mode_button_sets[layout_name] = buttons
            if layout_name == "fan":
                button_row.grid_remove()
        control_field, options = mode_control_options(FUNCTION_OPTIONS["Purificador"])
        self._configure_mode_buttons(control_field, options, None, False)

        choice_row = ctk.CTkFrame(card, fg_color="transparent")
        choice_row.pack(fill="x", padx=11, pady=(0, 5))
        choice_row.grid_columnconfigure(0, weight=1)
        self.function_buttons = self._build_button_group(
            choice_row,
            column=0,
            icon_name="power",
            options=FUNCTION_OPTIONS,
            labels={
                FUNCTION_OPTIONS["Ventilador"]: self._t("fan"),
                FUNCTION_OPTIONS["Purificador"]: self._t("purifier"),
            },
            command=self._select_function,
        )
        self._register_capability("D0310A", *self.function_buttons.values())

        light_row = ctk.CTkFrame(card, fg_color=COLORS["card"], corner_radius=12)
        light_row.pack(fill="x", padx=11, pady=(0, 5))
        ctk.CTkLabel(
            light_row,
            image=self.icons["lightbulb"],
            text="",
        ).pack(side="left", padx=(9, 3), pady=4)
        light_buttons_row = ctk.CTkFrame(light_row, fg_color="transparent")
        light_buttons_row.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=3)
        for column, (label, value) in enumerate(LIGHT_MODE_OPTIONS.items()):
            light_label = self._t(
                {0: "off", 1: "warm", 2: "sunrise", 3: "calm", 4: "breathing"}[
                    value
                ]
            )
            light_buttons_row.grid_columnconfigure(
                column,
                weight=1,
                uniform="light_modes",
            )
            button = ctk.CTkButton(
                light_buttons_row,
                text=light_label,
                width=50,
                height=29,
                corner_radius=8,
                font=self._font(size=9, weight="bold"),
                text_color=LIGHT_TEXT_COLORS[value],
                fg_color=COLORS["card_alt"],
                hover_color=COLORS["track"],
                command=lambda selected=value: self._select_light_mode(selected),
            )
            button.grid(row=0, column=column, sticky="ew", padx=1)
            self.light_mode_buttons[value] = button

        brightness = ctk.CTkFrame(card, fg_color=COLORS["card"], corner_radius=12)
        brightness.pack(fill="x", padx=11, pady=(0, 5))
        ctk.CTkLabel(
            brightness,
            image=self.icons["brightness_high"],
            text="",
        ).pack(side="left", padx=(9, 3), pady=4)
        brightness_row = ctk.CTkFrame(brightness, fg_color="transparent")
        brightness_row.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=3)
        for column, (label, value) in enumerate(BRIGHTNESS_OPTIONS.items()):
            brightness_label = self._t(
                {101: "auto", 123: "high", 115: "low", 0: "off"}[value]
            )
            brightness_row.grid_columnconfigure(
                column,
                weight=1,
                uniform="brightness",
            )
            button = ctk.CTkButton(
                brightness_row,
                text=brightness_label,
                width=1,
                height=31,
                corner_radius=9,
                font=self._font(size=10),
                fg_color=COLORS["card_alt"],
                hover_color=COLORS["track"],
                command=lambda selected=value: self._set_brightness(selected),
            )
            button.grid(row=0, column=column, sticky="ew", padx=2)
            self.brightness_buttons[value] = button
        self._register_capability("D03105", *self.brightness_buttons.values())

        timer_panel = ctk.CTkFrame(card, fg_color=COLORS["card"], corner_radius=12)
        timer_panel.pack(fill="x", padx=11, pady=(0, 5))
        timer_controls = ctk.CTkFrame(timer_panel, fg_color="transparent")
        timer_controls.pack(fill="x", padx=5, pady=(5, 4))
        timer_controls.grid_columnconfigure(1, weight=1)
        timer_controls.grid_rowconfigure(0, weight=1)
        timer_controls.grid_rowconfigure(1, weight=1)
        timer_indicator = ctk.CTkFrame(
            timer_controls,
            width=78,
            height=1,
            fg_color="transparent",
        )
        timer_indicator.grid(
            row=0,
            column=0,
            rowspan=2,
            sticky="nsew",
            padx=(2, 6),
        )
        timer_indicator.grid_propagate(False)
        timer_info = ctk.CTkFrame(timer_indicator, fg_color="transparent")
        timer_info.place(relx=0.5, rely=0.5, anchor="center")
        ctk.CTkLabel(
            timer_info,
            image=self.icons["clock"],
            text="",
        ).pack(pady=(0, 1))
        self.timer_deadline_label = ctk.CTkLabel(
            timer_info,
            text="",
            width=78,
            font=self._font(size=9),
            text_color=COLORS["muted"],
            anchor="center",
            wraplength=74,
        )
        self.timer_deadline_label.pack(fill="x")
        timer_grid = ctk.CTkFrame(timer_controls, fg_color="transparent")
        timer_grid.grid(row=0, column=1, rowspan=2, sticky="nsew")
        for column in range(7):
            timer_grid.grid_columnconfigure(column, weight=1)
        timer_grid.grid_rowconfigure(0, weight=1)
        timer_grid.grid_rowconfigure(1, weight=1)

        off_value, _off_label = TIMER_BUTTON_OPTIONS[0]
        off_button_label = self._t("off")
        off_button = ctk.CTkButton(
            timer_grid,
            text=off_button_label,
            height=29,
            corner_radius=9,
            font=self._font(size=10),
            fg_color=COLORS["card_alt"],
            hover_color=COLORS["track"],
            command=lambda selected=off_value: self._set_timer(selected),
        )
        off_button.grid(
            row=0,
            column=0,
            rowspan=2,
            sticky="nsew",
            padx=2,
            pady=2,
        )
        self.timer_buttons[off_value] = off_button
        self.timer_button_labels[off_value] = off_button_label

        for index, (value, label) in enumerate(TIMER_BUTTON_OPTIONS[1:]):
            button_label = (
                f"{value - 1} {self._t('hour_short')}"
            )
            button = ctk.CTkButton(
                timer_grid,
                text=button_label,
                height=29,
                corner_radius=9,
                font=self._font(size=10),
                fg_color=COLORS["card_alt"],
                hover_color=COLORS["track"],
                command=lambda selected=value: self._set_timer(selected),
            )
            button.grid(
                row=timer_hour_grid_position(index)[0],
                column=timer_hour_grid_position(index)[1],
                sticky="ew",
                padx=2,
                pady=2,
            )
            self.timer_buttons[value] = button
            self.timer_button_labels[value] = button_label
        self._register_capability("D03110", *self.timer_buttons.values())

    def _mode_option_label(self, layout_name: str, value: int) -> str:
        if layout_name == "fan":
            return str(value)
        return self._t(
            {
                0: "auto",
                17: "sleep",
                19: "medium",
                18: "turbo",
            }[value]
        )

    def _build_button_group(
        self,
        parent: Any,
        *,
        column: int,
        icon_name: str,
        options: dict[str, int],
        command: Callable[[int], None],
        labels: dict[int, str] | None = None,
    ) -> dict[int, ctk.CTkButton]:
        group = ctk.CTkFrame(parent, fg_color=COLORS["card"], corner_radius=12)
        group.grid(row=0, column=column, sticky="nsew")
        group.grid_columnconfigure(1, weight=1)
        group.grid_rowconfigure(0, minsize=37, weight=1)
        ctk.CTkLabel(
            group,
            image=self.icons[icon_name],
            text="",
        ).grid(row=0, column=0, padx=(8, 4), sticky="w")
        row = ctk.CTkFrame(group, fg_color="transparent")
        row.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=3)
        for index in range(len(options)):
            row.grid_columnconfigure(index, weight=1)
        buttons: dict[int, ctk.CTkButton] = {}
        for index, (label, value) in enumerate(options.items()):
            button = ctk.CTkButton(
                row,
                text=labels[value] if labels is not None else label,
                height=31,
                corner_radius=8,
                font=self._font(size=9),
                fg_color=COLORS["card_alt"],
                hover_color=COLORS["track"],
                command=lambda selected=value: command(selected),
            )
            button.grid(row=0, column=index, sticky="ew", padx=2)
            buttons[value] = button
        return buttons

    def _build_filter_card(self) -> None:
        card = self._card(self.content)
        card.pack(fill="x", padx=3, pady=3)
        for key, title_key in (
            ("prefilter", "filter_cleaning"),
            ("filter", "filter_life"),
        ):
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=11, pady=(5 if key == "prefilter" else 0, 5))
            ctk.CTkLabel(
                row,
                image=self.icons["broom" if key == "prefilter" else "filter"],
                text="",
            ).pack(
                side="left", padx=(0, 5)
            )
            label = ctk.CTkLabel(
                row,
                text=self._t(title_key),
                width=130,
                font=self._font(size=10, weight="bold"),
                text_color=COLORS["text"],
                anchor="w",
            )
            label.pack(side="left")
            self.filter_title_labels[key] = label
            progress = ctk.CTkProgressBar(
                row,
                height=8,
                corner_radius=7,
                fg_color=COLORS["track"],
                progress_color=COLORS["green"],
            )
            progress.pack(side="left", fill="x", expand=True, padx=(4, 9))
            progress.set(0)
            self.filter_bars[key] = progress
            percentage_label = ctk.CTkLabel(
                row,
                text="—",
                width=42,
                font=self._font(size=10, weight="bold"),
                text_color=COLORS["muted"],
                anchor="e",
            )
            percentage_label.pack(side="right")
            self.filter_labels[key] = percentage_label

    def _build_connection_card(self) -> None:
        card = ctk.CTkFrame(self.content, fg_color="transparent")
        card.pack(fill="x", padx=4, pady=(4, 0))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(5, 4))
        self.host_entry = ctk.CTkEntry(
            row,
            placeholder_text=self._t("ip_placeholder"),
            height=32,
            corner_radius=9,
            fg_color=COLORS["card"],
            border_color=COLORS["track"],
            text_color=COLORS["text"],
        )
        self.host_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.host_entry.insert(0, self.host)
        self.connect_button = ctk.CTkButton(
            row,
            text=self._t("save"),
            width=75,
            height=32,
            corner_radius=9,
            fg_color=COLORS["blue"],
            hover_color=COLORS["blue_hover"],
            command=self.connect,
        )
        self.connect_button.pack(side="right")

    def _create_tray_icon(self) -> None:
        self.tray_icon = pystray.Icon(
            "philips3220-10-airctrl-gui",
            build_icon_image(),
            APP_NAME,
            menu=self._tray_menu(),
        )
        self.tray_icon.run_detached()

    def _tray_menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem(self._t("tray_open"), self._tray_open, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(self._t("exit"), self._tray_exit),
        )

    def _toggle_language_menu(self) -> None:
        if self.language_menu is not None:
            self.language_menu.destroy()
            self.language_menu = None
            return

        menu = ctk.CTkScrollableFrame(
            self.root,
            width=252,
            height=360,
            fg_color=COLORS["surface"],
            corner_radius=11,
        )
        self.language_menu = menu
        menu.place(relx=1.0, x=-10, y=45, anchor="ne")
        menu.lift()
        for code in LANGUAGE_CODES:
            selected = code == self.language_code
            item = ctk.CTkButton(
                menu,
                text=f"{translate(code, 'language_name')} · {code}",
                image=self.flag_images[code],
                compound="left",
                anchor="w",
                height=31,
                corner_radius=7,
                fg_color=COLORS["blue"] if selected else "transparent",
                hover_color=COLORS["blue_hover"] if selected else COLORS["track"],
                font=self._font(size=11),
                command=lambda selected_code=code: self._set_language(
                    selected_code
                ),
            )
            item.pack(fill="x", padx=4, pady=1)

    def _set_language(self, code: str) -> None:
        if code not in LANGUAGE_CODES:
            raise ValueError(f"Unsupported language: {code}")
        if self.language_menu is not None:
            self.language_menu.destroy()
            self.language_menu = None
        if code == self.language_code:
            return
        try:
            self._save_config(self.host, self.poll_interval_seconds, code)
        except OSError as error:
            self._set_message("save_language_error", is_error=True, error=str(error))
            return

        self.language_code = code
        self._stop_light_animation()
        self._stop_timer_countdown()
        for child in self.root.winfo_children():
            child.destroy()
        self.language_menu = None
        self.toggle_buttons = {}
        self.capability_widgets = {}
        self.mode_buttons = {}
        self.mode_button_rows = {}
        self.mode_button_sets = {}
        self.mode_row = None
        self.mode_layout_key = None
        self.mode_visual_state = None
        self.function_buttons = {}
        self.light_mode_buttons = {}
        self.brightness_buttons = {}
        self.timer_buttons = {}
        self.timer_button_labels = {}
        self.interval_buttons = {}
        self.sensor_labels = {}
        self.filter_bars = {}
        self.filter_labels = {}
        self.sensor_title_labels = {}
        self.filter_title_labels = {}
        self._build_ui()
        self.tray_icon.menu = self._tray_menu()
        self.tray_icon.update_menu()

        if self.status is not None and self.status_host == self.host:
            self._render_status(self._status_for_render(self.status))
        if self.active_timer_value not in (None, 0):
            self._update_timer_countdown()
        if self.last_message is not None:
            key, values, is_error, append = self.last_message
            self._set_message(
                key,
                is_error=is_error,
                append=append,
                **values,
            )

    def _set_connection_status(self, key: str, **values: Any) -> None:
        self.connection_status = (key, values)
        self._render_connection_status()

    def _render_connection_status(self) -> None:
        key, values = self.connection_status
        color = (
            COLORS["green"]
            if key == "status_online"
            else COLORS["blue"]
            if key in {"status_connecting", "status_updating"}
            else COLORS["muted"]
        )
        self.connection_badge.configure(
            text=f"●  {self._t(key, **values)}",
            text_color=color,
        )

    def _tray_open(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        self.root.after(0, self.show_window)

    def _tray_exit(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        self.root.after(0, self.close)

    def show_window(self) -> None:
        if self.closing:
            return
        self.root.update_idletasks()
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        left, top, right, bottom = self._work_area()
        x = max(left, right - width - 8)
        y = max(top, bottom - height - 8)
        self.root.geometry(f"+{x}+{y}")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self._update_timer_countdown()
        if self.status is not None:
            self._render_light_controls(self.status)
        if self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
            self.next_poll = None
        self.refresh()

    def _work_area(self) -> tuple[int, int, int, int]:
        if os.name == "nt":
            class Rect(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = Rect()
            if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0
            ):
                return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _hide_if_focus_lost(self) -> None:
        if self.closing or self.root.state() == "withdrawn":
            return
        focus = self.root.focus_displayof()
        if focus is None or focus.winfo_toplevel() is not self.root:
            self.hide_window()

    def hide_window(self) -> None:
        self.root.withdraw()
        self._stop_light_animation()
        self._stop_timer_countdown()
        if self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
            self.next_poll = None

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self._stop_light_animation()
        self._stop_timer_countdown()
        self.tray_icon.stop()
        for future in tuple(self.worker_futures):
            future.cancel()
        self.executor.submit(self._close_worker)
        self.executor.shutdown(wait=False)
        self.power_executor.submit(self._close_power_worker)
        self.power_executor.shutdown(wait=False)
        self.root.destroy()

    def _set_message(
        self,
        message: str,
        *,
        is_error: bool = False,
        append: tuple[str, dict[str, Any]] | None = None,
        **values: Any,
    ) -> None:
        self.last_message = (message, values, is_error, append)
        if not is_error:
            self.message_label.configure(text="")
            if self.message_label.winfo_manager():
                self.message_label.pack_forget()
            return

        text = self._t(message, **values)
        if append is not None:
            text = f"{text} {self._t(append[0], **append[1])}"
        self.message_label.configure(text=text, text_color=COLORS["red"])
        if not self.message_label.winfo_manager():
            self.message_label.pack(
                fill="x",
                padx=17,
                pady=(0, 5),
                before=self.content,
            )

    def _run_operation(
        self,
        operation: Callable[[], Awaitable[Any]],
    ) -> OperationExecution:
        started = time.perf_counter()
        try:
            runner = getattr(self.worker_state, "runner", None)
            if runner is None:
                runner = asyncio.Runner()
                self.worker_state.runner = runner
            value = runner.run(operation())
        except Exception as error:
            return OperationExecution(
                value=None,
                error=error,
                elapsed_seconds=time.perf_counter() - started,
            )
        return OperationExecution(
            value=value,
            error=None,
            elapsed_seconds=time.perf_counter() - started,
        )

    def _close_worker(self) -> None:
        runner = getattr(self.worker_state, "runner", None)
        if runner is None:
            return
        try:
            runner.run(self.device_session.close())
        finally:
            self.worker_state.runner = None
            runner.close()

    def _close_power_worker(self) -> None:
        runner = getattr(self.worker_state, "runner", None)
        if runner is None:
            return
        try:
            runner.run(self.power_session.close())
        finally:
            self.worker_state.runner = None
            runner.close()

    def _submit(
        self,
        kind: str,
        host: str,
        operation: Callable[[], Awaitable[Any]],
        values: dict[str, int] | None = None,
    ) -> None:
        command_values = values or {}
        LOGGER.info("%s operation started", kind.capitalize())
        is_power_write = kind == "write" and set(command_values) == {"D03102"}
        executor = self.power_executor if is_power_write else self.executor
        future = executor.submit(self._run_operation, operation)
        self.worker_futures.add(future)
        future.add_done_callback(self.worker_futures.discard)
        future.add_done_callback(
            lambda completed: self._operation_done(kind, host, command_values, completed)
        )

    def _operation_done(
        self,
        kind: str,
        host: str,
        values: dict[str, int],
        future: Future[Any],
    ) -> None:
        try:
            execution = future.result()
        except Exception as error:
            LOGGER.error(
                "%s worker failed (%s)",
                kind.capitalize(),
                type(error).__name__,
            )
            message = self._operation_error_message(error)
            self.results.put((kind, "error", message, host, values, 0.0))
        else:
            if execution.error is not None:
                error = execution.error
                LOGGER.warning(
                    "%s operation failed in %.3f s (%s)",
                    kind.capitalize(),
                    execution.elapsed_seconds,
                    type(error).__name__,
                )
                message = self._operation_error_message(error)
                self.results.put(
                    (
                        kind,
                        "error",
                        message,
                        host,
                        values,
                        execution.elapsed_seconds,
                    )
                )
            else:
                LOGGER.info(
                    "%s operation succeeded in %.3f s",
                    kind.capitalize(),
                    execution.elapsed_seconds,
                )
                self.results.put(
                    (
                        kind,
                        "status",
                        execution.value,
                        host,
                        values,
                        execution.elapsed_seconds,
                    )
                )

    def _operation_error_message(self, error: Exception) -> str:
        if isinstance(error, TimeoutError):
            return self._t("timeout")
        known_errors = {
            "No se pudo leer el estado del purificador.": "read_failed",
            "No se pudo obtener el estado tras los nudges.": "read_failed",
            "La observación terminó antes de recibir estado.": "read_failed",
            "La observación no tiene una espera inicial de estado.": "read_failed",
            "El purificador no confirmó el cambio.": "write_unconfirmed",
        }
        error_text = str(error) or type(error).__name__
        key = known_errors.get(error_text)
        return self._t(key) if key is not None else error_text

    def _drain_results(self) -> None:
        if self.closing:
            return
        try:
            kind, outcome, payload, host, values, elapsed_seconds = (
                self.results.get_nowait()
            )
        except queue.Empty:
            pass
        else:
            elapsed_label = f"{elapsed_seconds:.1f}".replace(".", ",")
            if kind == "refresh":
                self.refresh_in_flight = False
            else:
                self.pending_writes -= 1
                for key, value in values.items():
                    if self.pending_controls.get(key) == value:
                        self.pending_controls.pop(key)
                        if outcome == "status" and host == self.host:
                            self.optimistic_controls[key] = value

            timer_request_is_current = (
                kind == "write"
                and "D03110" in values
                and self.pending_timer_value == values["D03110"]
            )
            if timer_request_is_current and outcome != "status":
                self.pending_timer_value = None
                self.pending_timer_remaining = None

            if host != self.host:
                self.refresh_requested = True
            elif outcome == "status":
                if kind == "write":
                    if "D03110" in values:
                        if timer_request_is_current:
                            self.optimistic_timer_value = values["D03110"]
                            self.timer_remaining_before_write = (
                                self.pending_timer_remaining
                            )
                    current_status = (
                        self.status
                        if self.status is not None and self.status_host == host
                        else {}
                    )
                    self._render_status(self._status_for_render(current_status))
                    self.refresh_requested = True
                else:
                    self.status = payload
                    self.status_host = host
                    for key, value in tuple(self.optimistic_controls.items()):
                        if payload.get(key) == value:
                            self.optimistic_controls.pop(key)
                    self._render_status(self._status_for_render(payload))
                self._set_connection_status(
                    "status_online",
                    elapsed=elapsed_label,
                )
                self._set_message(
                    "adjustment_applied" if kind == "write" else "data_updated",
                    is_error=bool(self.config_error),
                    append=self.config_error,
                )
            else:
                if kind == "refresh":
                    self._set_connection_status("status_not_connected")
                elif self.status is not None:
                    self._render_status(self._status_for_render(self.status))
                self._set_message(
                    "status_read_failed" if kind == "refresh" else "adjustment_failed",
                    is_error=True,
                    elapsed=elapsed_label,
                    error=payload,
                )

            if timer_request_is_current:
                self.pending_timer_value = None
                if outcome == "status" and host == self.host:
                    self._start_timer_countdown(values["D03110"])
                    if self.status is not None:
                        self._render_timer_controls(self.status)
                self.pending_timer_remaining = None

            if (
                self.refresh_requested
                and not self.refresh_in_flight
                and self.pending_writes == 0
                and self.root.state() != "withdrawn"
            ):
                self.refresh_requested = False
                self._schedule_refresh(POST_WRITE_REFRESH_DELAY_MS)
            elif (
                not self.refresh_in_flight
                and self.pending_writes == 0
                and self.root.state() != "withdrawn"
                and self.poll_interval_seconds > 0
            ):
                self._schedule_refresh(self.poll_interval_seconds * 1000)
        self.root.after(120, self._drain_results)

    def refresh(self) -> None:
        if self.closing:
            return
        if self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
            self.next_poll = None
        if self.refresh_in_flight or self.pending_writes:
            self.refresh_requested = True
            self._set_message("refresh_after_current")
            return
        self.refresh_requested = False
        self.refresh_in_flight = True
        host = self.host
        self._set_connection_status("status_updating")
        self._set_message("reading")
        self._submit("refresh", host, lambda: self.device_session.read_status(host))

    def _schedule_refresh(self, delay: int) -> None:
        if self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
        self.next_poll = self.root.after(delay, self._scheduled_refresh)

    def _scheduled_refresh(self) -> None:
        self.next_poll = None
        self.refresh()

    def connect(self) -> None:
        host = self.host_entry.get().strip()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            self._set_message("invalid_ip", is_error=True)
            return
        try:
            self._save_config(host, self.poll_interval_seconds)
        except OSError as error:
            self._set_message("save_ip_error", is_error=True, error=str(error))
            return
        if host != self.host and self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
            self.next_poll = None
        if host != self.host:
            self.selected_function = None
            self.optimistic_controls.clear()
            self.optimistic_timer_value = None
            self.timer_remaining_before_write = None
        self.host = host
        if self.refresh_in_flight or self.pending_writes:
            self.refresh_requested = True
            self._set_connection_status("status_connecting")
            self._set_message("ip_saved")
        else:
            self.refresh()

    def _set_poll_interval(self, seconds: int) -> None:
        self.poll_interval_seconds = seconds
        for value, button in self.interval_buttons.items():
            selected = value == seconds
            button.configure(
                fg_color=COLORS["blue"] if selected else COLORS["card_alt"],
                hover_color=COLORS["blue_hover"] if selected else COLORS["track"],
            )
        try:
            self._save_config(self.host, seconds)
        except OSError as error:
            self._set_message(
                "save_interval_error",
                is_error=True,
                error=str(error),
            )
        else:
            self._set_message(
                "updates_off" if seconds == 0 else "updates_every",
                interval=f"{seconds}s",
            )

        if self.next_poll is not None:
            self.root.after_cancel(self.next_poll)
            self.next_poll = None
        if (
            seconds > 0
            and not self.refresh_in_flight
            and self.pending_writes == 0
            and self.root.state() != "withdrawn"
        ):
            self._schedule_refresh(seconds * 1000)

    def _apply(self, values: dict[str, int]) -> bool:
        power_only = set(values) == {"D03102"}
        status_available = self.status is not None and self.status_host == self.host
        if not status_available and not power_only:
            self._set_message("waiting_data", is_error=True)
            return False
        missing = (
            []
            if power_only
            else [key for key in values if key not in (self.status or {})]
        )
        if missing:
            self._set_message(
                "unsupported_control",
                is_error=True,
                keys=", ".join(missing),
            )
            return False
        host = self.host
        queued = self.refresh_in_flight or self.pending_writes > 0
        self.pending_writes += 1
        self.pending_controls.update(values)
        self._render_status(self._status_for_render(self.status or {}))
        self._set_message("adjustment_queued" if queued else "applying")
        self._submit(
            "write",
            host,
            lambda: (
                self.power_session.write_controls(host, values)
                if set(values) == {"D03102"}
                else self.device_session.write_controls(host, values)
            ),
            values,
        )
        return True

    def _set_timer(self, value: int) -> None:
        self.pending_timer_value = value
        self.pending_timer_remaining = (
            timer_remaining_minutes(self.status) if self.status is not None else None
        )
        if not self._apply({"D03110": value}):
            self.pending_timer_value = None
            self.pending_timer_remaining = None
            return

    def _stop_timer_countdown(self) -> None:
        if self.timer_countdown_after is not None:
            self.root.after_cancel(self.timer_countdown_after)
            self.timer_countdown_after = None

    def _clear_timer_countdown(self) -> None:
        self._stop_timer_countdown()
        self.timer_deadline_monotonic = None
        self.timer_deadline_datetime = None
        self.timer_reported_remaining = None
        self.timer_deadline_label.configure(text="")
        for value, button in self.timer_buttons.items():
            label = self.timer_button_labels[value]
            if button.cget("text") != label:
                button.configure(text=label)

    def _start_timer_countdown(
        self,
        value: int,
        remaining_minutes: int | None = None,
    ) -> None:
        if value == 0:
            self._clear_timer_countdown()
            self.active_timer_value = 0
            return

        if self.active_timer_value is not None and self.active_timer_value != value:
            previous_button = self.timer_buttons[self.active_timer_value]
            previous_label = self.timer_button_labels[self.active_timer_value]
            if previous_button.cget("text") != previous_label:
                previous_button.configure(text=previous_label)

        duration = (
            timedelta(minutes=remaining_minutes)
            if remaining_minutes is not None
            else timer_duration(value)
        )
        if duration is None:
            self._clear_timer_countdown()
            self.active_timer_value = 0
            return

        seconds = duration.total_seconds()
        self.active_timer_value = value
        self.timer_reported_remaining = remaining_minutes
        self.timer_deadline_monotonic = time.monotonic() + seconds
        self.timer_deadline_datetime = datetime.fromtimestamp(
            time.time() + seconds
        ).astimezone()
        self._update_timer_countdown()

    def _timer_countdown_tick(self) -> None:
        self.timer_countdown_after = None
        self._update_timer_countdown()

    def _update_timer_countdown(self) -> None:
        self._stop_timer_countdown()
        if (
            self.active_timer_value is None
            or self.active_timer_value == 0
            or self.timer_deadline_monotonic is None
            or self.timer_deadline_datetime is None
        ):
            return

        remaining_seconds = max(
            0.0,
            self.timer_deadline_monotonic - time.monotonic(),
        )
        remaining_minutes = math.ceil(remaining_seconds / 60)
        text = (
            f"{self.timer_deadline_datetime:%H:%M}\n"
            f"{self._t('timer_minutes', minutes=remaining_minutes)}"
        )
        if self.timer_deadline_label.cget("text") != text:
            self.timer_deadline_label.configure(text=text)

        button = self.timer_buttons[self.active_timer_value]
        button_text = f"{remaining_minutes} {self._t('minute_short')}"
        if button.cget("text") != button_text:
            button.configure(text=button_text)

        if remaining_seconds > 0 and self.root.state() != "withdrawn":
            self.timer_countdown_after = self.root.after(
                15_000,
                self._timer_countdown_tick,
            )

    def _toggle(self, key: str) -> None:
        status_available = self.status is not None and self.status_host == self.host
        if key == "D03102":
            if status_available and key in self.status:
                current = self.pending_controls.get(
                    key,
                    self.optimistic_controls.get(key, self.status[key]),
                )
                self._apply({key: int(not bool(current))})
            else:
                self._apply({key: 1})
            return
        if not status_available:
            self._set_message("waiting_data", is_error=True)
            return
        if key not in self.status:
            self._set_message(
                "unsupported_control",
                is_error=True,
                keys=key,
            )
            return
        current = self.pending_controls.get(
            key,
            self.optimistic_controls.get(key, self.status[key]),
        )
        self._apply({key: int(not bool(current))})

    def _select_light_mode(self, value: int) -> None:
        self.last_light_mode = value
        if value == 0:
            self._apply(light_mode_controls(value))
            return
        if self.status is not None and self.status_host == self.host:
            current_brightness = self.status.get("D03105")
            if type(current_brightness) is int and current_brightness != 0:
                self.last_brightness = current_brightness
        self._apply(brightness_controls(self.last_brightness, value))

    def _set_brightness(self, value: int) -> None:
        if self.last_light_mode is None and self.status is not None:
            reported_mode = self.status.get("D03137")
            if type(reported_mode) is int and reported_mode in range(1, 5):
                self.last_light_mode = reported_mode
        if self.last_light_mode is None:
            self.last_light_mode = 1
        if value != BRIGHTNESS_OPTIONS["Apagado"]:
            self.last_brightness = value
        self._apply(brightness_controls(value, self.last_light_mode))

    def _render_status(self, status: dict[str, Any]) -> None:
        name = status.get("D01S03") or status.get("D01S04")
        model = status.get("D01S05") or self._t("model")
        details = (
            f"{name} · {model}"
            if name and str(name) not in {APP_NAME, "Philips Air"}
            else str(model)
        )
        self.device_name.configure(text=APP_NAME)
        self.device_model.configure(text=details)

        for key, unit in (
            ("D03221", "µg/m³"),
            ("D03120", "/12"),
            ("D03125", "%"),
        ):
            self.sensor_labels[key].configure(
                text=f"{display_number(status, key)} {unit}"
            )

        for key, button in self.toggle_buttons.items():
            enabled = key in status
            active = bool(status.get(key)) if enabled else False
            button.configure(
                state="normal" if enabled else "disabled",
                fg_color=COLORS["blue"] if active else COLORS["card_alt"],
                hover_color=COLORS["blue_hover"] if active else COLORS["track"],
                text_color=COLORS["text"] if enabled else COLORS["muted"],
            )
        function_value = displayed_function_value(
            status.get("D0310A"),
            self.selected_function,
        )
        self._render_mode_controls(status, function_value)
        for value, button in self.function_buttons.items():
            button.configure(
                fg_color=COLORS["blue"] if function_value == value else COLORS["card_alt"],
                hover_color=(
                    COLORS["blue_hover"]
                    if function_value == value
                    else COLORS["track"]
                ),
            )

        self._render_light_controls(status)

        brightness = status.get("D03105")
        for value, button in self.brightness_buttons.items():
            selected = brightness == value
            button.configure(
                fg_color=COLORS["blue"] if selected else COLORS["card_alt"],
                hover_color=COLORS["blue_hover"] if selected else COLORS["track"],
            )

        self._render_timer_controls(status)

        self._render_filter(
            "prefilter",
            status.get("D0520D"),
            status.get("D05207"),
        )
        self._render_filter(
            "filter",
            status.get("D0540E"),
            status.get("D05408"),
        )
        self._set_control_capabilities(status)

    def _render_timer_controls(self, status: dict[str, Any]) -> None:
        reported_value = status.get("D03110")
        selected_value = self.pending_timer_value

        if selected_value is None and self.optimistic_timer_value is not None:
            selected_value = self.optimistic_timer_value
            if timer_status_confirms(
                self.optimistic_timer_value,
                status,
                self.timer_remaining_before_write,
            ):
                self.optimistic_timer_value = None
                self.timer_remaining_before_write = None
                selected_value = None

        if selected_value is None and type(reported_value) is int:
            if reported_value in TIMER_STATUS_VALUES:
                selected_value = reported_value
                selection_changed = reported_value != self.active_timer_value
                if reported_value == 0:
                    if selection_changed or self.timer_deadline_monotonic is not None:
                        self._clear_timer_countdown()
                    self.active_timer_value = 0
                else:
                    if selection_changed:
                        self._clear_timer_countdown()
                        self.active_timer_value = reported_value
                    remaining = timer_remaining_minutes(status)
                    if remaining is not None and (
                        selection_changed
                        or self.timer_reported_remaining != remaining
                    ):
                        self._start_timer_countdown(reported_value, remaining)

        if selected_value is None:
            selected_value = self.active_timer_value
        if selected_value is None:
            selected_value = reported_value

        for value, button in self.timer_buttons.items():
            color = (
                COLORS["blue"]
                if selected_value == value
                else COLORS["card_alt"]
            )
            if button.cget("fg_color") != color:
                button.configure(
                    fg_color=color,
                    hover_color=(
                        COLORS["blue_hover"]
                        if selected_value == value
                        else COLORS["track"]
                    ),
                )

    def _render_mode_controls(
        self,
        status: dict[str, Any],
        function_value: Any,
    ) -> None:
        control_field, options = mode_control_options(function_value)
        self._configure_mode_buttons(
            control_field,
            options,
            status.get(control_field),
            control_field in status,
        )

    def _configure_mode_buttons(
        self,
        control_field: str,
        options: dict[str, int],
        current_value: Any,
        supported: bool,
    ) -> None:
        option_items = tuple(options.items())
        layout_key = (control_field, option_items)
        layout_changed = layout_key != self.mode_layout_key
        if layout_changed:
            if self.mode_row is None:
                raise RuntimeError("La fila de modos no está inicializada.")
            layout_name = "fan" if options == FAN_SPEED_OPTIONS else "purifier"
            for name, row in self.mode_button_rows.items():
                if name == layout_name:
                    if row.winfo_manager() != "grid":
                        row.grid()
                elif row.winfo_manager() == "grid":
                    row.grid_remove()
            self.mode_buttons = self.mode_button_sets[layout_name]
            self.mode_layout_key = layout_key

        visual_state = (current_value, supported)
        if not layout_changed and visual_state == self.mode_visual_state:
            return

        for value, button in self.mode_buttons.items():
            state = "normal" if supported else "disabled"
            color = COLORS["blue"] if current_value == value else COLORS["card_alt"]
            if button.cget("state") != state or button.cget("fg_color") != color:
                button.configure(
                    state=state,
                    fg_color=color,
                    hover_color=(
                        COLORS["blue_hover"]
                        if current_value == value
                        else COLORS["track"]
                    ),
                )
        self.mode_visual_state = visual_state

    def _select_function(self, value: int) -> None:
        if (
            self.status is None
            or self.status_host != self.host
            or "D0310A" not in self.status
        ):
            self._apply({"D0310A": value})
            return
        self.selected_function = value
        self._apply({"D0310A": value})

    def _status_for_render(self, status: dict[str, Any]) -> dict[str, Any]:
        return {**status, **self.optimistic_controls, **self.pending_controls}

    def _render_light_controls(self, status: dict[str, Any]) -> None:
        lamp_mode = status.get("D03135")
        ambient_mode = status.get("D03137")
        if (
            type(ambient_mode) is int
            and ambient_mode in range(1, 5)
            and (lamp_mode == 2 or self.last_light_mode is None)
        ):
            self.last_light_mode = ambient_mode
        elif lamp_mode == 0 and self.last_light_mode is None:
            self.last_light_mode = 0
        if lamp_mode == 0:
            selected = 0
        elif (
            lamp_mode == 2
            and type(ambient_mode) is int
            and ambient_mode in range(1, 5)
        ):
            selected = ambient_mode
        else:
            selected = None

        self.current_light_mode = selected
        self._stop_light_animation()
        for value, button in self.light_mode_buttons.items():
            supported = "D03135" in status and (
                value == 0 or "D03137" in status
            )
            button.configure(
                state="normal" if supported else "disabled",
                fg_color=COLORS["blue"] if selected == value else COLORS["card_alt"],
                hover_color=(
                    COLORS["blue_hover"] if selected == value else COLORS["track"]
                ),
                text_color=LIGHT_TEXT_COLORS[value],
            )

        if selected == 4 and self.root.state() != "withdrawn":
            self._animate_light_mode()

    def _stop_light_animation(self) -> None:
        if self.light_animation_after is not None:
            self.root.after_cancel(self.light_animation_after)
            self.light_animation_after = None

    def _animate_light_mode(self) -> None:
        self.light_animation_after = None
        if (
            self.closing
            or self.current_light_mode != 4
            or self.root.state() == "withdrawn"
        ):
            return

        value = self.current_light_mode
        self.light_animation_phase = (self.light_animation_phase + 0.45) % (2 * math.pi)
        amount = 0.15 + 0.85 * (1 + math.sin(self.light_animation_phase)) / 2
        self.light_mode_buttons[value].configure(
            text_color=blend_hex("#9B791A", LIGHT_TEXT_COLORS[value], amount)
        )
        self.light_animation_after = self.root.after(500, self._animate_light_mode)

    def _set_control_capabilities(self, status: dict[str, Any]) -> None:
        for key, widgets in self.capability_widgets.items():
            state = "normal" if key == "D03102" or key in status else "disabled"
            for widget in widgets:
                widget.configure(state=state)
        for value, button in self.light_mode_buttons.items():
            supported = "D03135" in status and (
                value == 0 or "D03137" in status
            )
            button.configure(state="normal" if supported else "disabled")

    def _render_filter(self, key: str, remaining: Any, total: Any) -> None:
        percentage = remaining_percent(remaining, total)
        color = filter_color(percentage)
        self.filter_bars[key].configure(progress_color=color)
        self.filter_labels[key].configure(text_color=color)
        if percentage is None:
            self.filter_labels[key].configure(text="—")
            self.filter_bars[key].set(0)
            return
        self.filter_labels[key].configure(text=f"{percentage}%")
        self.filter_bars[key].set(percentage / 100)

    def run(self) -> None:
        self.root.mainloop()


def make_exe_icon(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    build_icon_image(256).save(
        path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def configured_logging_enabled() -> bool:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DEFAULT_FILE_LOGGING_ENABLED
    except (OSError, json.JSONDecodeError):
        return DEFAULT_FILE_LOGGING_ENABLED
    if not isinstance(data, dict):
        return DEFAULT_FILE_LOGGING_ENABLED
    enabled = data.get("logging", DEFAULT_FILE_LOGGING_ENABLED)
    return enabled if isinstance(enabled, bool) else DEFAULT_FILE_LOGGING_ENABLED


def configure_logging(enabled: bool = DEFAULT_FILE_LOGGING_ENABLED) -> None:
    LOGGER.propagate = False
    LOGGER.setLevel(logging.INFO if enabled else logging.CRITICAL + 1)
    for handler in tuple(LOGGER.handlers):
        if isinstance(handler, (RotatingFileHandler, logging.NullHandler)):
            LOGGER.removeHandler(handler)
            handler.close()
    if not enabled:
        LOGGER.addHandler(logging.NullHandler())
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=1_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    LOGGER.addHandler(handler)


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--make-icon", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args, _ = parser.parse_known_args()

    if args.make_icon:
        make_exe_icon(args.make_icon)
        return
    if args.self_test:
        configure_logging(configured_logging_enabled())
        status = asyncio.run(read_device(DEFAULT_HOST))
        if not {"D01S05", "D0310C", "D03221"}.issubset(status):
            raise RuntimeError("La lectura de prueba no contiene los campos esperados.")
        return
    configure_logging(configured_logging_enabled())
    LOGGER.info("Philips Air started")
    PhilipsAirTray().run()


if __name__ == "__main__":
    main()

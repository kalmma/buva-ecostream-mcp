#!/usr/bin/env python3
"""
Buva EcoStream MCP Server
=========================
Verbindt Claude met de Buva EcoStream WTW-unit via native WebSocket.

Protocol (reverse-engineered via epodegrid/ecostream_homeassistant_integration):
  - WebSocket URL : ws://{host}/  (poort 80, root pad)
  - Heartbeat     : stuur "{}" elke 10 seconden
  - Data ontvangen: JSON-berichten met geneste structuur { status: {}, config: {}, ... }
  - Commando sturen: { "config": { ... } }

Configuratie via omgevingsvariabelen:
  ECOSTREAM_HOST   IP-adres van het apparaat  (verplicht)
  ECOSTREAM_PORT   WebSocket-poort            (standaard: 80)

Gebruik:
  pip install -r requirements.txt
  ECOSTREAM_HOST=192.168.1.100 python server.py
"""

import asyncio
import json
import logging
import os
import sys
import time
from typing import Any

import websockets
import websockets.exceptions
import mcp.server.stdio
import mcp.types as types
from mcp.server import Server

# ---------------------------------------------------------------------------
# Configuratie
# ---------------------------------------------------------------------------
HOST = os.environ.get("ECOSTREAM_HOST", "").strip()
PORT = int(os.environ.get("ECOSTREAM_PORT", "80"))

if not HOST:
    print(
        "ERROR: Stel ECOSTREAM_HOST in op het IP-adres van je EcoStream.\n"
        "Voorbeeld:\n"
        '  ECOSTREAM_HOST=192.168.1.100 python server.py\n'
        "Of via claude_desktop_config.json:\n"
        '  "env": { "ECOSTREAM_HOST": "192.168.1.100" }',
        file=sys.stderr,
    )
    sys.exit(1)

WS_URL = f"ws://{HOST}:{PORT}/"
HEARTBEAT_INTERVAL = 10   # seconden
STALE_TIMEOUT = 30        # seconden zonder data → reconnect
RECONNECT_INITIAL = 10    # seconden wachten na fout
RECONNECT_MAX = 60        # maximale backoff

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("ecostream-mcp")

# ---------------------------------------------------------------------------
# Toestand — gevuld door de WebSocket achtergrondtaak
# ---------------------------------------------------------------------------
_data: dict[str, Any] = {}          # geneste data: { status: {}, config: {}, ... }
_last_message_ts: float = 0.0
_ws_connected: bool = False
_ws: Any = None                      # actieve websocket verbinding


def _status() -> dict[str, Any]:
    return _data.get("status") or {}


def _config() -> dict[str, Any]:
    return _data.get("config") or {}


def _system() -> dict[str, Any]:
    return _data.get("system") or {}


def _wifi() -> dict[str, Any]:
    return _data.get("comm_wifi") or {}


# ---------------------------------------------------------------------------
# WebSocket achtergrondtaak
# ---------------------------------------------------------------------------

async def _ws_loop() -> None:
    """Persistent WebSocket verbinding met reconnect en heartbeat."""
    global _ws_connected, _ws, _last_message_ts
    backoff = RECONNECT_INITIAL

    while True:
        try:
            logger.info("Verbinden met EcoStream op %s", WS_URL)
            async with websockets.connect(WS_URL) as ws:
                _ws = ws
                _ws_connected = True
                _last_message_ts = time.time()
                backoff = RECONNECT_INITIAL
                logger.info("EcoStream WebSocket verbonden")

                # Lees-loop met heartbeat timeout
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=HEARTBEAT_INTERVAL)
                        _last_message_ts = time.time()
                        _handle_message(raw)
                    except asyncio.TimeoutError:
                        # Geen bericht → stuur heartbeat
                        try:
                            await ws.send("{}")
                            logger.debug("Heartbeat verzonden")
                        except Exception:
                            break

                        # Controleer op verouderde verbinding
                        if time.time() - _last_message_ts > STALE_TIMEOUT:
                            logger.warning(
                                "Geen data van EcoStream voor >%ss, reconnect...",
                                STALE_TIMEOUT,
                            )
                            break

        except websockets.exceptions.ConnectionClosed as err:
            logger.warning("EcoStream WS verbinding verbroken: %s", err)
        except OSError as err:
            logger.warning("EcoStream niet bereikbaar: %s", err)
        except Exception as err:
            logger.exception("Onverwachte fout in WS-loop: %s", err)
        finally:
            _ws = None
            _ws_connected = False

        logger.info("Reconnect over %ss...", backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, RECONNECT_MAX)


def _handle_message(raw: str) -> None:
    """Verwerk een binnenkomend JSON-bericht en merge in _data."""
    global _data
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("Ongeldig JSON ontvangen: %s", raw[:100])
        return

    if not isinstance(payload, dict):
        return

    # Deep merge: sub-dicts samenvoegen in plaats van vervangen
    for key, value in payload.items():
        if isinstance(_data.get(key), dict) and isinstance(value, dict):
            _data[key] = {**_data[key], **value}
        else:
            _data[key] = value

    logger.debug("Data bijgewerkt: %s", list(payload.keys()))


async def _send(payload: dict[str, Any]) -> None:
    """Stuur JSON naar het apparaat via de actieve WebSocket."""
    if _ws is None or not _ws_connected:
        raise ConnectionError(
            f"Niet verbonden met EcoStream op {WS_URL}. "
            "Controleer het IP-adres en of het apparaat bereikbaar is."
        )
    msg = json.dumps(payload)
    await _ws.send(msg)
    logger.debug("Verzonden: %s", msg)


# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------

def _fmt_state() -> str:
    if not _data:
        age = time.time() - _last_message_ts if _last_message_ts else None
        if not _ws_connected:
            return f"⚠️ Niet verbonden met EcoStream ({WS_URL})"
        return "⏳ Verbonden, wachten op eerste data..."

    s = _status()
    c = _config()
    sys_ = _system()
    wifi = _wifi()

    lines = ["**Buva EcoStream — actuele toestand**", ""]

    # Luchtkwaliteit
    co2 = s.get("sensor_eco2_eta")
    tvoc = s.get("sensor_tvoc_eta")
    hum = s.get("sensor_rh_eta")
    ext_co2 = s.get("sensor_ext_co2")
    if any(v is not None for v in [co2, tvoc, hum]):
        lines.append("**Luchtkwaliteit**")
        if co2 is not None:
            lines.append(f"  CO₂:          {round(float(co2))} ppm")
        if tvoc is not None:
            lines.append(f"  TVOC:         {round(float(tvoc))} ppb")
        if hum is not None:
            lines.append(f"  Vochtigheid:  {round(float(hum))} %")
        if ext_co2 is not None:
            lines.append(f"  Ext. CO₂:     {round(float(ext_co2))} ppm")
        lines.append("")

    # Temperaturen
    t_eta = s.get("sensor_temp_eta")
    t_eha = s.get("sensor_temp_eha")
    t_oda = s.get("sensor_temp_oda")
    if any(v is not None for v in [t_eta, t_eha, t_oda]):
        lines.append("**Temperaturen**")
        if t_eta is not None:
            lines.append(f"  ETA (afvoer):    {round(float(t_eta), 1)} °C")
        if t_eha is not None:
            lines.append(f"  EHA (uitstoot):  {round(float(t_eha), 1)} °C")
        if t_oda is not None:
            lines.append(f"  ODA (buiten):    {round(float(t_oda), 1)} °C")

        # WTW-rendement
        try:
            eta_f = float(t_eta)
            eha_f = float(t_eha)
            oda_f = float(t_oda)
            denom = eta_f - oda_f
            if denom > 0:
                eff = max(0.0, min(100.0, (eta_f - eha_f) / denom * 100))
                lines.append(f"  WTW-rendement:   {round(eff, 1)} %")
        except (TypeError, ValueError):
            pass
        lines.append("")

    # Ventilatie
    qset = s.get("qset")
    fan_sup = s.get("fan_sup_speed")
    fan_exh = s.get("fan_eha_speed")
    bypass = s.get("bypass_pos")
    override_left = s.get("override_set_time_left")
    sp_low = c.get("setpoint_low")
    sp_mid = c.get("setpoint_mid")
    sp_high = c.get("setpoint_high")
    if any(v is not None for v in [qset, fan_sup, fan_exh]):
        lines.append("**Ventilatie**")
        if qset is not None:
            lines.append(f"  Qset (setpoint):   {round(float(qset))} m³/h")
        if fan_sup is not None:
            lines.append(f"  Toevoer-toeren:   {round(float(fan_sup))} rpm")
        if fan_exh is not None:
            lines.append(f"  Afvoer-toeren:    {round(float(fan_exh))} rpm")
        if bypass is not None:
            lines.append(f"  Bypass:           {round(float(bypass))} %")
        if sp_low is not None:
            lines.append(f"  Setpoint laag:    {round(float(sp_low), 1)} m³/h")
        if sp_mid is not None:
            lines.append(f"  Setpoint midden:  {round(float(sp_mid), 1)} m³/h")
        if sp_high is not None:
            lines.append(f"  Setpoint hoog:    {round(float(sp_high), 1)} m³/h")
        lines.append("")

    # Modus
    sched = c.get("schedule_enabled")
    summer = c.get("sum_com_enabled")
    sum_temp = c.get("sum_com_temp")
    lines.append("**Modus**")
    if override_left is not None:
        secs = int(float(override_left))
        if secs > 0:
            mins = secs // 60
            lines.append(f"  Override resterend: {mins}m {secs % 60}s")
        else:
            lines.append("  Override: inactief")
    if sched is not None:
        lines.append(f"  Schema:        {'✅ aan' if sched else '❌ uit'}")
    if summer is not None:
        label = f"✅ aan (drempel: {sum_temp} °C)" if summer and sum_temp is not None else ("✅ aan" if summer else "❌ uit")
        lines.append(f"  Zomercomfort:  {label}")
    lines.append("")

    # WiFi / systeem
    ip = wifi.get("wifi_ip")
    ssid = wifi.get("ssid")
    rssi = wifi.get("rssi")
    uptime = sys_.get("uptime")
    if any(v is not None for v in [ip, ssid, uptime]):
        lines.append("**Systeem**")
        if ssid:
            lines.append(f"  WiFi SSID: {ssid}")
        if ip:
            lines.append(f"  WiFi IP:   {ip}")
        if rssi is not None:
            lines.append(f"  WiFi RSSI: {rssi} dBm")
        if uptime is not None:
            u = int(uptime)
            d, rem = divmod(u, 86400)
            h, rem = divmod(rem, 3600)
            m = rem // 60
            lines.append(f"  Uptime:    {d}d {h}h {m}m")
        lines.append("")

    status_str = "🟢 verbonden" if _ws_connected else "🔴 niet verbonden"
    lines.append(f"*WebSocket: {status_str} — {WS_URL}*")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------
server = Server("ecostream")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="get_status",
            description=(
                "Haal de actuele toestand op van de Buva EcoStream: "
                "CO₂, TVOC, vochtigheid, temperaturen (ETA/EHA/ODA), "
                "ventilatiesnelheid (m³/h), fan-toeren, bypass-positie, "
                "WTW-rendement, schema, zomercomfort, WiFi en uptime."
            ),
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        types.Tool(
            name="set_preset",
            description=(
                "Zet de ventilatie op een vooringesteld niveau: laag, midden of hoog. "
                "De bijbehorende m³/h waarden komen uit de apparaatconfiguratie."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "preset": {
                        "type": "string",
                        "enum": ["low", "mid", "high"],
                        "description": "Ventilatiepositie: low / mid / high",
                    },
                    "duration_minutes": {
                        "type": "integer",
                        "description": "Override-duur in minuten (standaard: 60)",
                        "minimum": 1,
                        "maximum": 480,
                    },
                },
                "required": ["preset"],
            },
        ),
        types.Tool(
            name="set_airflow",
            description="Stel een exacte luchtstroom in (m³/h) met een optionele tijdsduur.",
            inputSchema={
                "type": "object",
                "properties": {
                    "qset": {
                        "type": "number",
                        "description": "Gewenste luchtstroom in m³/h (typisch 60–350)",
                        "minimum": 0,
                        "maximum": 500,
                    },
                    "duration_minutes": {
                        "type": "integer",
                        "description": "Override-duur in minuten (standaard: 60)",
                        "minimum": 1,
                        "maximum": 480,
                    },
                },
                "required": ["qset"],
            },
        ),
        types.Tool(
            name="stop_override",
            description=(
                "Stop de actieve handmatige override (preset, boost of luchtstroom). "
                "Het apparaat valt terug op het schema of de standaardinstellingen."
            ),
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        types.Tool(
            name="set_boost",
            description=(
                "Start boost-modus: ventilatiestand hoog gedurende een ingesteld aantal minuten. "
                "Boost gebruikt de 'hoog'-setpoint van het apparaat als doelwaarde. "
                "Stop boost met stop_override of door het uit te zetten."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "duration_minutes": {
                        "type": "integer",
                        "enum": [5, 10, 15, 30, 60],
                        "description": "Boost-duur in minuten",
                    },
                },
                "required": ["duration_minutes"],
            },
        ),
        types.Tool(
            name="set_bypass",
            description="Open of sluit de bypass-klep van de WTW-unit handmatig.",
            inputSchema={
                "type": "object",
                "properties": {
                    "open": {
                        "type": "boolean",
                        "description": "true = bypass open (geen warmte-terugwinning), false = bypass dicht",
                    }
                },
                "required": ["open"],
            },
        ),
        types.Tool(
            name="set_schedule",
            description="Zet het ingebouwde ventilatieschema van het apparaat aan of uit.",
            inputSchema={
                "type": "object",
                "properties": {
                    "enabled": {
                        "type": "boolean",
                        "description": "true = schema aan, false = schema uit",
                    }
                },
                "required": ["enabled"],
            },
        ),
        types.Tool(
            name="set_summer_comfort",
            description=(
                "Zet zomercomfort-modus aan of uit. "
                "Bij zomercomfort opent de bypass automatisch als de buitentemperatuur "
                "lager is dan de ingestelde drempelwaarde — handig voor nachtventilatie."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "enabled": {
                        "type": "boolean",
                        "description": "true = zomercomfort aan, false = uit",
                    },
                    "temperature": {
                        "type": "integer",
                        "description": "Drempeltemperatuur in °C (15–30, standaard: 22)",
                        "minimum": 15,
                        "maximum": 30,
                    },
                },
                "required": ["enabled"],
            },
        ),
        types.Tool(
            name="reset_filter",
            description=(
                "Reset de filtertimer na het vervangen van het filter. "
                "Stel filter_days in op het aantal dagen tot de volgende vervanging (standaard: 180)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "filter_days": {
                        "type": "integer",
                        "description": "Dagen tot volgende filtervervanging (standaard: 180)",
                        "minimum": 1,
                        "maximum": 730,
                    },
                },
                "required": [],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    try:
        result = await _dispatch(name, arguments)
    except ConnectionError as err:
        result = f"⚠️ Verbindingsfout: {err}"
    except Exception as err:
        result = f"❌ Fout bij '{name}': {err}"
    return [types.TextContent(type="text", text=str(result))]


async def _dispatch(name: str, args: dict) -> str:

    if name == "get_status":
        return _fmt_state()

    elif name == "set_preset":
        preset = args["preset"]
        duration_min = args.get("duration_minutes", 60)

        # Haal setpoint op uit apparaatconfiguratie
        key_map = {"low": "setpoint_low", "mid": "setpoint_mid", "high": "setpoint_high"}
        cfg_key = key_map[preset]
        qset_raw = _config().get(cfg_key)

        if qset_raw is None:
            return (
                f"⚠️ Setpoint voor preset '{preset}' niet beschikbaar in apparaatdata. "
                "Wacht tot de WebSocket data heeft ontvangen en probeer opnieuw."
            )

        qset = float(qset_raw)
        await _send({
            "config": {
                "man_override_set": qset,
                "man_override_set_time": duration_min * 60,
            }
        })
        return f"✅ Preset '{preset}' ingesteld: {round(qset, 1)} m³/h voor {duration_min} minuten."

    elif name == "set_airflow":
        qset = float(args["qset"])
        duration_min = args.get("duration_minutes", 60)
        await _send({
            "config": {
                "man_override_set": qset,
                "man_override_set_time": duration_min * 60,
            }
        })
        return f"✅ Luchtstroom ingesteld op {qset} m³/h voor {duration_min} minuten."

    elif name == "stop_override":
        await _send({"config": {"man_override_set_time": 0}})
        return "✅ Override gestopt. Apparaat valt terug op schema of standaardinstellingen."

    elif name == "set_boost":
        duration_min = args["duration_minutes"]
        qset_raw = _config().get("setpoint_high")
        if qset_raw is None:
            return (
                "⚠️ Setpoint hoog niet beschikbaar in apparaatdata. "
                "Wacht tot de WebSocket data heeft ontvangen en probeer opnieuw."
            )
        qset = float(qset_raw)
        await _send({
            "config": {
                "man_override_set": qset,
                "man_override_set_time": duration_min * 60,
            }
        })
        return f"✅ Boost gestart: {round(qset, 1)} m³/h voor {duration_min} minuten."

    elif name == "set_bypass":
        open_ = args["open"]
        await _send({"config": {"man_override_bypass": 100 if open_ else 0}})
        return f"✅ Bypass {'geopend' if open_ else 'gesloten'}."

    elif name == "set_schedule":
        enabled = args["enabled"]
        await _send({"config": {"schedule_enabled": enabled}})
        return f"✅ Schema {'ingeschakeld' if enabled else 'uitgeschakeld'}."

    elif name == "set_summer_comfort":
        enabled = args["enabled"]
        temp = args.get("temperature", 22)
        cfg: dict[str, Any] = {"sum_com_enabled": enabled}
        if enabled:
            cfg["sum_com_temp"] = temp
        await _send({"config": cfg})
        label = f"aan (drempel: {temp} °C)" if enabled else "uit"
        return f"✅ Zomercomfort {label}."

    elif name == "reset_filter":
        filter_days = args.get("filter_days", 180)
        new_ts = int(time.time() + filter_days * 86400)
        await _send({"config": {"filter_datetime": new_ts}})
        return f"✅ Filtertimer gereset. Volgende vervanging over {filter_days} dagen."

    else:
        return f"Onbekende tool: {name}"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    logger.info("EcoStream MCP gestart — apparaat: %s", WS_URL)

    # Start WebSocket achtergrondtaak
    ws_task = asyncio.create_task(_ws_loop(), name="ecostream_ws")

    try:
        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        ws_task.cancel()
        try:
            await ws_task
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    asyncio.run(main())

#!/usr/bin/env python3
"""
Buva EcoStream MCP — Installatiescript
=======================================
Vraagt het IP-adres van je EcoStream, installeert dependencies,
en schrijft de Claude Desktop configuratie automatisch.
"""

import json
import os
import platform
import re
import socket
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def print_step(n: int, total: int, text: str) -> None:
    print(f"\n[{n}/{total}] {text}")
    print("─" * 50)


def ask(prompt: str, default: str = "") -> str:
    if default:
        answer = input(f"{prompt} [{default}]: ").strip()
        return answer if answer else default
    return input(f"{prompt}: ").strip()


def is_valid_ip(ip: str) -> bool:
    pattern = r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$"
    if not re.match(pattern, ip):
        return False
    return all(0 <= int(p) <= 255 for p in ip.split("."))


def test_connection(host: str, port: int = 80, timeout: int = 3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def claude_config_path() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    elif system == "Windows":
        appdata = os.environ.get("APPDATA", "")
        return Path(appdata) / "Claude" / "claude_desktop_config.json"
    else:
        return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


# ---------------------------------------------------------------------------
# Stappen
# ---------------------------------------------------------------------------

TOTAL_STEPS = 4


def step_ip() -> str:
    print_step(1, TOTAL_STEPS, "IP-adres van je Buva EcoStream")
    print("Vind het IP-adres in je router (DHCP-tabel) of in de BUVA-app.")
    print("Tip: wijs een vast IP toe in je router zodat het nooit verandert.\n")

    while True:
        ip = ask("IP-adres EcoStream")
        if not ip:
            print("  ❌ Geen IP ingevoerd, probeer opnieuw.")
            continue
        if not is_valid_ip(ip):
            print(f"  ❌ '{ip}' ziet er niet uit als een geldig IP-adres.")
            continue

        print(f"\n  Verbinding testen met {ip}:80 ...", end=" ", flush=True)
        if test_connection(ip):
            print("✅ bereikbaar!")
        else:
            print("⚠️  niet bereikbaar.")
            cont = ask("Toch doorgaan met dit IP? (j/n)", default="j").lower()
            if cont not in ("j", "y", "ja", "yes"):
                continue

        return ip


def step_deps(script_dir: Path) -> None:
    print_step(2, TOTAL_STEPS, "Python-dependencies installeren")
    req = script_dir / "requirements.txt"
    if not req.exists():
        print("  ⚠️  requirements.txt niet gevonden — sla installatie over.")
        return

    print(f"  pip install -r {req}\n")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(req)],
        capture_output=False,
    )
    if result.returncode != 0:
        print("\n  ❌ Dependencies installeren mislukt.")
        print("  Probeer handmatig: pip install -r requirements.txt")
        sys.exit(1)
    print("\n  ✅ Dependencies geïnstalleerd.")


def step_config(host: str, script_dir: Path) -> None:
    print_step(3, TOTAL_STEPS, "Claude Desktop configuratie bijwerken")

    server_py = script_dir / "server.py"
    config_path = claude_config_path()

    print(f"  Configuratiebestand: {config_path}")

    # Lees bestaande config
    existing: dict = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as err:
            print(f"  ⚠️  Kan bestaande config niet lezen ({err}), begin met lege config.")

    # Voeg EcoStream toe
    existing.setdefault("mcpServers", {})
    existing["mcpServers"]["ecostream"] = {
        "command": sys.executable,
        "args": [str(server_py)],
        "env": {
            "ECOSTREAM_HOST": host,
            "ECOSTREAM_PORT": "80",
        },
    }

    # Schrijf terug
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"  ✅ EcoStream MCP toegevoegd aan {config_path}")
    print(f"     Host: {host}")
    print(f"     Server: {server_py}")


def step_done() -> None:
    print_step(4, TOTAL_STEPS, "Klaar!")
    print("  ✅ Installatie voltooid.\n")
    print("  Wat nu:")
    print("  1. Herstart Claude Desktop")
    print("  2. De EcoStream tools verschijnen automatisch")
    print("  3. Vraag Claude: 'Wat is de huidige CO₂-waarde?'\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    print("\n╔══════════════════════════════════════╗")
    print("║   Buva EcoStream MCP — Installatie   ║")
    print("╚══════════════════════════════════════╝\n")

    script_dir = Path(__file__).parent.resolve()

    host = step_ip()
    step_deps(script_dir)
    step_config(host, script_dir)
    step_done()


if __name__ == "__main__":
    main()

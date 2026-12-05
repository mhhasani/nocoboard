"""Start registered board profiles on separate loopback ports."""

import argparse
import json
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", type=Path)
    args = parser.parse_args()
    registry = args.registry.expanduser().resolve()
    entries = tomllib.loads(registry.read_text()).get("board", [])
    if not entries:
        parser.error("Add at least one [[board]] entry.")
    ports = [entry["port"] for entry in entries]
    if len(set(ports)) != len(ports) or any(type(port) is not int or not 1024 <= port <= 65535 for port in ports):
        parser.error("Board ports must be unique integers between 1024 and 65535.")
    for entry in entries:
        if not entry.get("demo") and not (registry.parent / entry.get("config", "")).is_file():
            parser.error(f'Missing config for {entry["name"]}.')
    links = [{"name": entry["name"], "url": f"http://127.0.0.1:{entry['port']}/"} for entry in entries]
    processes = []
    try:
        for entry in entries:
            env = os.environ | {"TASK_BOARD_REGISTRY": json.dumps(links)}
            env.pop("TASK_BOARD_CONFIG", None)
            env.pop("TASK_BOARD_DEMO", None)
            if entry.get("demo"):
                env |= {"TASK_BOARD_DEMO": "1", "TASK_BOARD_DEMO_NAME": entry["name"]}
            else:
                env["TASK_BOARD_CONFIG"] = str(registry.parent / entry["config"])
            processes.append(subprocess.Popen([sys.executable, "-B", str(HERE / "board.py"),
                                               "--port", str(entry["port"])], env=env))
        while all(child.poll() is None for child in processes):
            time.sleep(.5)
        return next((child.returncode for child in processes if child.returncode), 1)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in processes:
            if child.poll() is None:
                child.terminate()
        for child in processes:
            child.wait()


if __name__ == "__main__":
    sys.exit(main())

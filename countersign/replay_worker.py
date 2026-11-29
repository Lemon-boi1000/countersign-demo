"""Replay worker: runs ONE branch's code over last week's payments, in its own process.

Countersign never loads the code it is judging into its own process. Instead it starts this
worker once for the old code and once for the new code. The worker:
  1. reads the config, replay data and gateway log from the base branch (--base),
  2. loads the API handler and any in-repo caller code from the branch being tested (--code),
  3. builds each payment's request and runs the handler,
  4. prints one line of plain JSON per payment and exits.

Whatever the code under test does in here (rewriting functions, patching modules) stays in
here. The judge in the parent process only ever sees the numbers this worker prints.

Each output line: {"id": ..., "request": {...}, "out": paise or null, "outcome": "sent" | "refused" | "crashed", "error": "..."}
  refused  the code turned the payment away on purpose (it raised ValueError)
  crashed  the code failed with any other error

Started by countersign.sandbox; not meant to be run by hand.
"""

import json
import sys
from pathlib import Path

# The worker is started as a plain script, so put the trusted Countersign code (the folder this
# file lives in, from the base branch) on the import path. Code under test is loaded by file path
# and never put on the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from countersign.common import load_config, load_handler, read_gateway_log, read_refunds, request_builder  # noqa: E402


def run(base: Path, code: Path) -> None:
    config = load_config(base)
    money = config["money"]
    rows = read_refunds(base / config["replay_data"], money)
    ledger = {row["id"]: row["asked"] for row in rows}
    log = {e["caller"]: e for e in read_gateway_log(base / config["gateway_log"])}
    builders = {c: request_builder(e, code, config, ledger) for c, e in log.items()}
    handler = load_handler(code, config["handler"])
    out_field = money["result_amount"]

    write = sys.stdout.write
    for row in rows:
        line = {"id": row["id"], "request": None, "out": None, "outcome": "crashed", "error": None}
        try:
            line["request"] = builders[row["caller"]](row)
            result = handler(line["request"])
            line["out"], line["outcome"] = result[out_field], "sent"
        except ValueError as e:
            line["outcome"], line["error"] = "refused", str(e)[:200]
        except Exception as e:  # noqa: BLE001 - any crash in the code under test is a result, not our crash
            line["outcome"], line["error"] = "crashed", f"{type(e).__name__}: {str(e)[:200]}"
        write(json.dumps(line, default=str) + "\n")


if __name__ == "__main__":
    args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
    run(Path(args["--base"]), Path(args["--code"]))

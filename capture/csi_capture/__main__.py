"""python -m csi_capture receive|summarize ..."""
import sys

from . import process, receiver

USAGE = """usage:
  python -m csi_capture receive [--port 5105] [--record-dir DIR] [--probe-ms 50] [--duration-s 60]
  python -m csi_capture summarize path/to/packets.jsonl
"""

if len(sys.argv) < 2 or sys.argv[1] not in ("receive", "summarize"):
    print(USAGE)
    sys.exit(2)
if sys.argv[1] == "receive":
    receiver.main(sys.argv[2:])
else:
    process.summarize(sys.argv[2])

"""YuleLog stream worker.

Started by the plugin's stream server for each active YuleLog channel. Reads
its JSON config from stdin, writes MPEG-TS to stdout and logs to stderr. It
runs outside Dispatcharr's gevent-patched process so the encoder pipes and
source threads get real OS threads.
"""

import json
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine.pipeline import Channel  # noqa: E402


def main():
    level = os.environ.get("YULELOG_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(stream=sys.stderr, level=getattr(logging, level, logging.INFO),
                        format="[ylworker] %(levelname)s: %(name)s: %(message)s")
    raw = sys.stdin.buffer.read(1024 * 1024)
    cfg = json.loads(raw or b"{}")
    channel = Channel(cfg)

    def _term(*_):
        channel.stop.set()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    try:
        return channel.run()
    finally:
        channel.shutdown()


if __name__ == "__main__":
    sys.exit(main())

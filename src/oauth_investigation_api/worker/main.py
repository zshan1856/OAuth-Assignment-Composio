"""Worker command entry point.

The process deliberately refuses to idle or claim work until the lease-fenced
queue consumer is implemented in a later slice.
"""

import sys

from .config import WorkerConfigurationError, WorkerSettings


def main() -> int:
    try:
        WorkerSettings.from_environment()
    except WorkerConfigurationError:
        sys.stderr.write("Worker configuration is incomplete; refusing to start.\n")
        return 2

    sys.stderr.write(
        "Worker execution is not implemented yet; refusing to start an idle worker.\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

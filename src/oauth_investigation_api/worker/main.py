"""Worker command entry point.

Queue consumption is deliberately fail-closed until a real run handler is
registered. A queue claim without stage execution and fenced persistence would
strand a run in the running state until lease expiry.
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
        "Worker queue consumer is not enabled: no investigation run handler is registered. "
        "Refusing to claim work.\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

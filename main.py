import argparse

from theia.ipc import send_trigger
from theia.ui import run


def main(argv=None):
    parser = argparse.ArgumentParser(description="Theia desktop assistant")
    parser.add_argument("--trigger", action="store_true", help="Toggle voice recording in a running Theia window.")
    parser.add_argument("--hands-free", action="store_true", help="Toggle hands-free listening in a running Theia window.")
    parser.add_argument("--show", action="store_true", help="Bring the running Theia window to the front.")
    args = parser.parse_args(argv)

    if args.trigger and send_trigger("toggle-record"):
        return 0
    if args.hands_free and send_trigger("hands-free"):
        return 0
    if args.show and send_trigger("show"):
        return 0
    return run()


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import os
import platform
import sys
from pathlib import Path

from .paths import ROOT, WORKSTATION


def main():
    parser = argparse.ArgumentParser(prog='shellorscreen')
    commands = parser.add_subparsers(dest='command', required=True)
    if (ROOT/'host-wheels').is_dir() and platform.system() == 'Linux' and platform.machine() == 'x86_64':
        commands.add_parser('serve', help='Start the local frozen workstation and evaluator')
        if sys.argv[1:2] == ['serve']:
            os.execv(sys.executable, [sys.executable, str(WORKSTATION/'frozen-host.py'), *sys.argv[2:]])

    evaluate = commands.add_parser('evaluate', help='Run and grade a manifest on the local workstation')
    evaluate.add_argument('--manifest', type=Path, default=ROOT/'release/main-manifest.json')
    preflight = commands.add_parser('preflight', help='Check model tool calls and screenshot coordinates')
    replay = commands.add_parser('replay', help='Execute a frozen reference route on the local workstation')
    for command in (evaluate, replay):
        command.add_argument('--connection', type=Path, required=True, help='connection.json written by serve')
    for command in (evaluate, preflight):
        command.add_argument('--model', type=Path, required=True)
        command.add_argument('--output', type=Path, required=True)
    replay.add_argument('--task', type=Path, required=True)
    replay.add_argument('--route', help='Reference route ID (default: first declared reference)')
    replay.add_argument('--output', type=Path, help='New attempt directory (default: under runs/replay)')
    progress = commands.add_parser('progress', help='Show the local evaluation summary')
    progress.add_argument('--output', type=Path, required=True)
    progress.add_argument('--watch', action='store_true', help='Refresh every five seconds')

    args = parser.parse_args()
    if args.command == 'evaluate':
        from .evaluator.runner import run
    elif args.command == 'replay':
        from .evaluator.replay import run
    elif args.command == 'progress':
        from .evaluator.progress import run
    else:
        from .evaluator.preflight import run
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        parser.exit(2, f'shellorscreen {args.command}: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())

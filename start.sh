#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 -c "import sys; sys.exit(sys.version_info < (3, 11))" || { echo "Task Board needs Python 3.11 or newer." >&2; exit 1; }
case "${1-}" in
  --boards) shift; exec python3 -B launch_profiles.py "$@" ;;
  --demo) shift; export TASK_BOARD_DEMO=1 ;;
esac
exec python3 -B board.py "$@"

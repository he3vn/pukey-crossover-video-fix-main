#!/usr/bin/env bash
exec "$(cd "$(dirname "$0")" && pwd)/source/run-action.sh" uninstall "$@"

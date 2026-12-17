#!/bin/zsh
set -eu
PROJECT_ROOT="${0:A:h}"
export HYPEROS_AVD_WORKSPACE="${HYPEROS_AVD_WORKSPACE:-$PROJECT_ROOT/work/os4-official}"
if [[ ! -f "$HYPEROS_AVD_WORKSPACE/local/runtime.json" &&
      "$HYPEROS_AVD_WORKSPACE" == "$PROJECT_ROOT/work/os4-official" &&
      -f "$HOME/.android/local/runtime.json" &&
      -f "$HOME/.android/HyperOS-AVD-runtime/scripts/launch.py" ]]; then
    export HYPEROS_AVD_WORKSPACE="$HOME/.android"
    exec python3 -B "$HYPEROS_AVD_WORKSPACE/HyperOS-AVD-runtime/scripts/launch.py" "$@"
fi
if [[ ! -f "$HYPEROS_AVD_WORKSPACE/local/runtime.json" ]]; then
    print -u2 'Install the official OS4 Release first: ./Setup.command --bundle /path/to/manifest.json'
    exit 1
fi
exec python3 "$PROJECT_ROOT/scripts/launch.py" "$@"

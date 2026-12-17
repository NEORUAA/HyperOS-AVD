#!/bin/zsh
set -eu
exec "${0:A:h}/Start-HyperOS4-Official.command" --no-rear-display "$@"

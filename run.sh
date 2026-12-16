#!/usr/bin/env bash
# Registre factures. Commands: setup, check, serve, run, test, regenerate, adduser NAME [admin]
cd "$(dirname "$0")" && exec python3 -m app "$@"

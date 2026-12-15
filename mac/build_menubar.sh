#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p build
swiftc -O -module-cache-path /tmp/swift-module-cache ShikharOSMenu.swift -framework AppKit -o build/ShikharOSMenu
echo "Built mac/build/ShikharOSMenu"
echo "Run it with: ./mac/build/ShikharOSMenu"

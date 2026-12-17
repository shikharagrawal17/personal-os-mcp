#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p build
CACHE="/tmp/swift-module-cache"

echo "Building ShikharOS Mac Productivity Suite..."
swiftc -O -module-cache-path "$CACHE" ShikharOSMenu.swift -framework AppKit -o build/ShikharOSMenu
swiftc -O -module-cache-path "$CACHE" ShikharOSCommon.swift ShikharOSSpotlight.swift -framework AppKit -framework Carbon -o build/ShikharOSSpotlight
swiftc -O -module-cache-path "$CACHE" ShikharOSCommon.swift ShikharOSFocus.swift -framework AppKit -o build/ShikharOSFocus
swiftc -O -module-cache-path "$CACHE" ShikharOSCommon.swift ShikharOSShelf.swift -framework AppKit -o build/ShikharOSShelf

echo "Built all 4 apps in mac/build/:"
ls -lh build/ShikharOS*

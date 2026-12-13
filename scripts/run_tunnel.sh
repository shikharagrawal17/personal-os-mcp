#!/usr/bin/env bash
set -euo pipefail

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "cloudflared not found. Install on macOS with: brew install cloudflared"
  exit 1
fi

echo "Starting Cloudflare Quick Tunnel to http://localhost:8000 ..."
echo "Copy the generated https://*.trycloudflare.com URL and:"
echo "  1. Set PUBLIC_BASE_URL to it in .env and restart gateway"
echo "  2. Paste <URL>/mcp into gemini.google.com -> Settings -> Connected Apps -> Custom Apps"
exec cloudflared tunnel --url http://localhost:8000

#!/bin/sh
# Builds the patched Unabridged. Usage: build.sh <unabridged checkout> <output.tar.gz>
# It unpacks to unabridged-remote.app, not unabridged.app: Unabridged only updates
# itself from a folder with its own name, and an update would drop the patch.
set -eu
patches="$(cd "$(dirname "$0")" && pwd)"
. "$HOME/.cargo/env"
cd "$1"
cargo build --release --locked -p better-audible
app="$(mktemp -d)/unabridged-remote.app"
mkdir -p "$app/bin" "$app/share"
install -m755 target/release/better-audible "$app/bin/unabridged"
strip "$app/bin/unabridged"
install -m755 "$patches/unabridged-run" "$app/bin/unabridged-run"
cp assets/macos/AppIcon.png LICENSE-MIT LICENSE-APACHE THIRD-PARTY.md "$app/share/"
tar -C "$(dirname "$app")" -czf "$2" unabridged-remote.app

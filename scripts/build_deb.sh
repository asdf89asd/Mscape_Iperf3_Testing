#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="2.0.0"
ARCH="all"
OUT="$ROOT/dist"
PKG="$OUT/iperf3-test-platform_${VERSION}_${ARCH}"
rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/opt/iperf3-test-platform/app" "$PKG/usr/bin" "$PKG/usr/share/applications"
cp "$ROOT/main.py" "$PKG/opt/iperf3-test-platform/"
cp "$ROOT/README.md" "$PKG/opt/iperf3-test-platform/"
cp "$ROOT/app/"*.py "$PKG/opt/iperf3-test-platform/app/"
cp "$ROOT/packaging/debian/control" "$PKG/DEBIAN/control"
cp "$ROOT/packaging/debian/postinst" "$PKG/DEBIAN/postinst"
cp "$ROOT/packaging/debian/prerm" "$PKG/DEBIAN/prerm"
sed -i 's/\r$//' "$PKG/DEBIAN/control" "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/prerm"
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/prerm"
cp "$ROOT/packaging/debian/iperf3-test-platform.desktop" "$PKG/usr/share/applications/"
cat > "$PKG/usr/bin/iperf3-test-platform" <<'EOF'
#!/bin/sh
exec python3 /opt/iperf3-test-platform/main.py "$@"
EOF
chmod 755 "$PKG/usr/bin/iperf3-test-platform"
mkdir -p "$OUT"
rm -f "$OUT"/iperf3-test-platform_*.deb
dpkg-deb --build --root-owner-group "$PKG" "$OUT/iperf3-test-platform_${VERSION}_${ARCH}.deb"
rm -rf "$PKG"
echo "完成：$OUT/iperf3-test-platform_${VERSION}_${ARCH}.deb"

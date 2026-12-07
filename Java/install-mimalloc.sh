#!/usr/bin/env bash
# Install mimalloc into AleForge Java images at a fixed path for panel LD_PRELOAD.
# Panel config: PTERODACTYL_MIMALLOC_PATH=/usr/local/lib/libmimalloc.so
set -euo pipefail

DEST_DIR=/usr/local/lib
DEST_LINK="${DEST_DIR}/libmimalloc.so"
VERSION="${MIMALLOC_VERSION:-v2.1.7}"

apt-get update
apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    ca-certificates \
    git

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

git clone --depth 1 --branch "$VERSION" https://github.com/microsoft/mimalloc.git "$tmpdir/mimalloc"
cmake -S "$tmpdir/mimalloc" -B "$tmpdir/build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DMI_BUILD_TESTS=OFF \
    -DMI_BUILD_OBJECT=OFF \
    -DMI_BUILD_STATIC=OFF
cmake --build "$tmpdir/build" --config Release -j"$(nproc)"

shopt -s nullglob
built=( "$tmpdir"/build/libmimalloc.so* )
if [ ${#built[@]} -eq 0 ]; then
    echo "mimalloc shared library was not produced" >&2
    exit 1
fi

mkdir -p "$DEST_DIR"
cp -a "${built[@]}" "$DEST_DIR/"

# Prefer the unversioned .so if cmake emitted one; otherwise link the highest soname.
if [ -e "$DEST_DIR/libmimalloc.so" ]; then
    :
elif [ -e "$DEST_DIR/libmimalloc.so.2" ]; then
    ln -sfn libmimalloc.so.2 "$DEST_LINK"
else
    latest="$(ls -1 "$DEST_DIR"/libmimalloc.so.* | sort -V | tail -n1)"
    ln -sfn "$(basename "$latest")" "$DEST_LINK"
fi

# Drop build tooling so runtime images stay lean.
apt-get purge -y --auto-remove build-essential cmake git
apt-get clean
rm -rf /var/lib/apt/lists/*

test -e "$DEST_LINK"
echo "Installed mimalloc at $DEST_LINK"

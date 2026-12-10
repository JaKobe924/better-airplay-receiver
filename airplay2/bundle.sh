#!/bin/sh
# Collect binaries and their non-glibc shared libraries into one relocatable folder.
#   bundle.sh <shairport-sync> <nqptp> <dest> <shairport version> <nqptp version>
set -eu

SHAIRPORT="$1"
NQPTP="$2"
DEST="$3"

mkdir -p "$DEST/bin" "$DEST/lib"
install -m 0755 "$SHAIRPORT" "$DEST/bin/shairport-sync"
install -m 0755 "$NQPTP" "$DEST/bin/nqptp"
strip "$DEST/bin/shairport-sync" "$DEST/bin/nqptp"

# glibc and the loader stay with the system: they must match the running kernel/loader
is_system_lib() {
  case "$(basename "$1")" in
    ld-linux*|libc.so*|libm.so*|libdl.so*|libpthread.so*|librt.so*|libresolv.so*|libutil.so*) return 0 ;;
    *) return 1 ;;
  esac
}

for binary in "$DEST/bin/shairport-sync" "$DEST/bin/nqptp"; do
  ldd "$binary" | awk '/=> \// { print $3 }' | while read -r lib; do
    is_system_lib "$lib" && continue
    cp -L "$lib" "$DEST/lib/"
  done
done
strip --strip-unneeded "$DEST"/lib/*.so* || true

# binaries look in ../lib, libraries next to themselves
patchelf --set-rpath '$ORIGIN/../lib' "$DEST/bin/shairport-sync" "$DEST/bin/nqptp"
for lib in "$DEST"/lib/*.so*; do
  patchelf --set-rpath '$ORIGIN' "$lib"
done

# the bundle must resolve everything from itself plus glibc
for binary in "$DEST/bin/shairport-sync" "$DEST/bin/nqptp"; do
  if LD_LIBRARY_PATH= ldd "$binary" | grep -q "not found"; then
    ldd "$binary"
    echo "unresolved libraries in $binary" >&2
    exit 1
  fi
done

{
  echo "shairport-sync $4"
  echo "nqptp $5"
  echo "arch $(uname -m)"
  echo "built $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  "$DEST/bin/shairport-sync" --version | sed 's/^/shairport-sync --version: /'
} > "$DEST/VERSION"
cat "$DEST/VERSION"
du -sh "$DEST"

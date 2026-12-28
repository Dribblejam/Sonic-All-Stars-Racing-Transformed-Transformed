#!/bin/sh
# Configure (first time) and build the runtime with the VS Build Tools' CMake/Ninja and LLVM clang.
# usage: sh tools/build.sh [extra cmake --build args]
VS="/c/Program Files (x86)/Microsoft Visual Studio/2022/BuildTools/Common7/IDE/CommonExtensions/Microsoft/CMake"
export PATH="$VS/CMake/bin:$VS/Ninja:/c/Program Files/LLVM/bin:$PATH"
cd "$(dirname "$0")/.." || exit 1
if [ ! -f build/build.ninja ]; then
  cmake -S . -B build -G Ninja -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_BUILD_TYPE=Release || exit 1
fi
cmake --build build "$@" || exit 1
# ANGLE (libEGL/libGLESv2, D3D11 backend) for the desktop window: a copy already installed on this
# machine, never committed. Override with SAART_ANGLE_DIR.
ANGLE="${SAART_ANGLE_DIR:-/c/Program Files/Razer/RazerAppEngine/app-4.0.827}"
for f in libEGL.dll libGLESv2.dll; do
  [ -f "build/$f" ] || cp "$ANGLE/$f" build/ || { echo "ANGLE not found in $ANGLE (set SAART_ANGLE_DIR)"; exit 1; }
done

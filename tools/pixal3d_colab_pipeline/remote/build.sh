#!/bin/bash
# Build the Drive build cache (tools/pixal3d_colab_pipeline/DESIGN.md "Build cache"). Pushed to /content/p3dc/build.sh by
# `colab_manager.py build-cache` with /content/p3dc/build.env and /content/p3dc/local.patch, started detached; progress
# in /content/p3dc/build.status (last line DONE or FAILED ...), log /content/p3dc/build.log.
#
# build.env: P3DC_REPO P3DC_COMMIT P3DC_ARCHS P3DC_CACHE P3DC_CACHE_INFO P3DC_PATCH_SHA256 (the two paths are full rclone paths)
# and P3DC_KIND: gpu (default; CUDA trellis-cli + post-replay; needs nvcc, not a GPU) or cpu (post-replay without CUDA, for the
# CPU runtimes of the GPU/CPU split; GGML_NATIVE off so it runs on any x86-64 runtime).

D=/content/p3dc
. "$D/build.env"
S=/content/pixal3d/src
: > "$D/build.status"
exec > "$D/build.log" 2>&1
step() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" | tee -a "$D/build.status"; }
fail() { step "FAILED $*"; exit 1; }

KIND=${P3DC_KIND:-gpu}
step "start $KIND build, $(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1), $(nproc) cpus"
command -v rclone >/dev/null 2>&1 || (curl -fsS https://rclone.org/install.sh | bash >/dev/null 2>&1)
command -v rclone >/dev/null 2>&1 || fail "rclone could not be installed"
command -v ninja >/dev/null 2>&1 || pip -q install ninja || fail "ninja could not be installed"

if [ -d "$S" ]; then find "$S" -mindepth 1 -delete; fi
mkdir -p "$S"
step clone
git clone --recursive "$P3DC_REPO" "$S" || fail "git clone"
cd "$S" || fail "no source folder"
git checkout "$P3DC_COMMIT" || fail "git checkout $P3DC_COMMIT"
git submodule update --init --recursive || fail "git submodule update"
git apply --whitespace=nowarn "$D/local.patch" || fail "the local patch does not apply"

step configure
if [ "$KIND" = cpu ]; then
  cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF || fail cmake
  TARGETS="post-replay"
else
  export PATH="/usr/local/cuda/bin:$PATH"
  if ! command -v nvcc >/dev/null 2>&1; then
    # A CPU runtime: the compiler and the dev libraries of the GPU runtimes' toolkit (CUDA $P3DC_CUDA_APT, Ubuntu 24.04) from
    # NVIDIA's apt repository; linking needs only the libcuda stub. No GPU is needed to compile.
    V=${P3DC_CUDA_APT:-13-0}
    step "install CUDA $V (no nvcc on this runtime)"
    if ! ls /etc/apt/sources.list.d/ 2>/dev/null | grep -q cuda; then
      curl -fsSL -o /tmp/cuda-keyring.deb https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb \
        && dpkg -i /tmp/cuda-keyring.deb || fail "the CUDA apt repository could not be added"
    fi
    apt-get update -q || fail "apt-get update"
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q cuda-nvcc-$V cuda-cudart-dev-$V cuda-driver-dev-$V cuda-cccl-$V \
      cuda-nvrtc-dev-$V libcublas-dev-$V || fail "the CUDA $V packages could not be installed"
    export PATH="/usr/local/cuda-${V/-/.}/bin:$PATH"
    command -v nvcc >/dev/null 2>&1 || fail "no nvcc after installing CUDA $V"
  fi
  cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$P3DC_ARCHS" || fail cmake
  TARGETS="trellis-cli post-replay"
fi
step build
cmake --build build -j"$(nproc)" --target $TARGETS || fail build

step pack
cd "$S/build" || fail "no build folder"
find . -maxdepth 2 \( -name trellis-cli -o -name post-replay -o -name "*.so*" \) -printf "%P\n" > "$D/build_files.txt"
[ -s "$D/build_files.txt" ] || fail "nothing to pack"
tar czf "$D/pixal3d_build.tgz" -T "$D/build_files.txt" || fail tar
python3 - "$D" <<PY || fail "build_info.json"
import json, pathlib, subprocess, sys, time
d = pathlib.Path(sys.argv[1])
run = lambda c: subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()
(d / 'build_info.json').write_text(json.dumps({
    'repo': '$P3DC_REPO', 'commit': run('git -C $S rev-parse HEAD'), 'patch_sha256': '$P3DC_PATCH_SHA256',
    'kind': '$KIND', 'cuda_archs': '$P3DC_ARCHS', 'nvcc': run('nvcc --version | tail -1'), 'gpu': run('nvidia-smi --query-gpu=name --format=csv,noheader | head -1'),
    'built_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'bytes': (d / 'pixal3d_build.tgz').stat().st_size,
    'files': (d / 'build_files.txt').read_text().split()}, indent=1) + '\n')
PY

step upload
rclone copyto "$D/pixal3d_build.tgz" "$P3DC_CACHE" --retries 5 -q || fail "upload of the build cache"
rclone copyto "$D/build_info.json" "$P3DC_CACHE_INFO" --retries 5 -q || fail "upload of build_info.json"
step DONE

---
name: caffe-from-source
description: Build BVLC Caffe 1.0.0 from source on modern Ubuntu (CPU-only) and run
  the CIFAR-10 quick training for exactly 500 iterations, fixing the protobuf-3.21
  and OpenCV-4 compatibility breakages that stop the stock build from compiling.
triggers:
- caffe
- build caffe
- compile caffe
- caffe from source
- train caffe
- bvlc caffe
- cifar10
- cifar-10
- caffe cifar
- cifar10 quick
- make caffe
version: 1.0.0
schema_version: 2
skill_id: caffe-from-source
task_families:
- machine-learning
- native-build
capabilities:
- native-compilation
- dependency-management
aliases:
- caffe-build
- caffe-cifar-10
- bvlc-caffe
- caffe-cpu
stack:
  languages:
  - cpp
  - shell
  frameworks:
  - caffe
  independent: true
preconditions:
- Ubuntu with apt available and internet access to clone BVLC/caffe and fetch CIFAR-10
- a C++ toolchain (build-essential) and either make or cmake
- CPU-only target (no CUDA required)
required_tools:
- git
- make
- apt-get
exclusions:
- GPU/CUDA Caffe builds (this skill configures CPU_ONLY)
- Caffe2 or PyTorch (unrelated codebases)
- training recipes other than the cifar10 quick solver
sections:
- id: requirements
  heading: What Done Looks Like
  stage: plan
  requires_sections: []
- id: build-recipe
  heading: Build Recipe
  stage: implement
  requires_sections:
  - requirements
- id: compat-fixes
  heading: Known Compatibility Breakages
  stage: implement
  requires_sections:
  - build-recipe
- id: train-and-verify
  heading: Train and Verify
  stage: implement
  requires_sections:
  - build-recipe
- id: pitfalls
  heading: Pitfalls
  stage: review
  requires_sections: []
metadata_source: authored
---

# Build Caffe 1.0.0 From Source and Train CIFAR-10

Clone BVLC Caffe to `/app/caffe`, build it CPU-only, and run the cifar10 quick
solver for exactly 500 iterations. On modern Ubuntu (24.04) the stock 1.0.0
source does not compile: you must patch two API breakages first. The single
most common failure is spending the whole time budget on `Makefile.config` and
never running `make`. **Run `make` early and iterate on the compiler errors.**

## What Done Looks Like

The verifier (`tests/test_outputs.py`) checks all of:

- A built binary at `/app/caffe/.build_release/tools/caffe.bin` (make) **or**
  `/app/caffe/build/tools/caffe` (cmake). `caffe --version` must print `1.0.0`.
- `Makefile.config` with `CPU_ONLY := 1` (make) or `CMakeCache.txt` with
  `CPU_ONLY:BOOL=ON` (cmake).
- `examples/cifar10/cifar10_quick_solver.prototxt` reading (whitespace ignored)
  `solver_mode: CPU` and `max_iter: 500`.
- A trained model `examples/cifar10/cifar10_quick_iter_500.caffemodel`
  (> 100 KB — a real snapshot, not a stub).
- `/app/caffe/training_output.txt` containing `Iteration 500`, no
  `Iteration 501`, `loss =` and `accuracy =` lines, > 10 iteration logs.
- `caffe test` over 100 iterations gives accuracy > 0.45, and within 0.05 of
  the final training accuracy.

Version 1.0.0 is the commit `9b89154` on `master`; check that out rather than
trusting a tag.

## Build Recipe

Install dependencies, clone, configure CPU-only, patch, then build:

```bash
apt-get update
apt-get install -y build-essential cmake git pkg-config wget \
  libprotobuf-dev libleveldb-dev libsnappy-dev libopencv-dev \
  libhdf5-serial-dev protobuf-compiler libatlas-base-dev libboost-all-dev \
  libgflags-dev libgoogle-glog-dev liblmdb-dev

# Ubuntu ships OpenCV headers under opencv4/ and HDF5 under hdf5/serial/.
# Symlink them where Caffe's build expects them.
ln -sf /usr/include/opencv4/opencv2 /usr/include/opencv2
ln -sf /usr/include/hdf5/serial/* /usr/include/
ARCH=$(uname -m)   # x86_64 or aarch64
ln -sf /usr/lib/$ARCH-linux-gnu/libhdf5_serial_hl.so /usr/lib/$ARCH-linux-gnu/libhdf5_hl.so 2>/dev/null || true
ln -sf /usr/lib/$ARCH-linux-gnu/libhdf5_serial.so   /usr/lib/$ARCH-linux-gnu/libhdf5.so    2>/dev/null || true

cd /app
git clone https://github.com/BVLC/caffe.git
cd caffe
git checkout 9b89154

cp Makefile.config.example Makefile.config
# The only mandatory Makefile.config change is CPU-only. Leave BLAS at the
# default 'atlas' (libatlas-base-dev provides it).
sed -i 's/# CPU_ONLY := 1/CPU_ONLY := 1/' Makefile.config
# Tell the build this is OpenCV 4 and link the split modules it needs.
echo 'OPENCV_VERSION := 4' >> Makefile.config
echo 'LIBRARIES += opencv_core opencv_imgproc opencv_highgui opencv_imgcodecs' >> Makefile.config
```

If the HDF5 include/lib symlinks are not enough, append the serial paths to
`INCLUDE_DIRS` / `LIBRARY_DIRS` in `Makefile.config`
(`/usr/include/hdf5/serial` and `/usr/lib/$ARCH-linux-gnu/hdf5/serial`).

Apply the patches in the next section, then build immediately:

```bash
make -j$(nproc) all
```

Build `make` first and read the first error it throws; do not keep editing
config speculatively. Each compat fix below is a response to one concrete
compiler error, so iterate: patch, re-run `make`, repeat. The repo's `nproc`
is capped at 4 cores to avoid OOM, so `-j$(nproc)` is safe. CMake is an
alternative (`mkdir build && cd build && cmake -DCPU_ONLY=ON .. && make -j4`,
binary at `build/tools/caffe`), but the `make` path with `Makefile.config` is
the better-trodden route and is what the verifier's primary binary path
expects.

## Known Compatibility Breakages

These two are near-certain on Ubuntu 24.04. Apply them before `make`; confirm
each against the actual error text rather than assuming.

**1. protobuf ≥ 3.21 removed the 2-argument `SetTotalBytesLimit`.** The error
looks like `no matching function for call to ... SetTotalBytesLimit(int, int)`.
The second argument (the warning threshold) was dropped. Fix in
`src/caffe/util/io.cpp`:

```bash
sed -i 's/coded_input->SetTotalBytesLimit(kProtoReadBytesLimit, 536870912);/coded_input->SetTotalBytesLimit(kProtoReadBytesLimit);/' src/caffe/util/io.cpp
```

**2. OpenCV 4 renamed the `CV_LOAD_IMAGE_*` constants to `cv::IMREAD_*`.** The
error names an undeclared `CV_LOAD_IMAGE_COLOR` / `CV_LOAD_IMAGE_GRAYSCALE`.
Rename them in the files that use them:

```bash
sed -i 's/CV_LOAD_IMAGE_COLOR/cv::IMREAD_COLOR/g; s/CV_LOAD_IMAGE_GRAYSCALE/cv::IMREAD_GRAYSCALE/g' \
  src/caffe/util/io.cpp src/caffe/layers/window_data_layer.cpp
```

Other breakages are possible depending on the toolchain; treat them as a
**class of problem**, not a fixed list, and let the compiler error point you to
the fix:

- Other removed/renamed OpenCV 4 symbols (e.g. `CV_BGR2GRAY` → `cv::COLOR_BGR2GRAY`):
  grep the source for `CV_` and rename to the `cv::` enum the error suggests.
- A C++ standard mismatch (newer GCC defaults to a later standard). If a header
  fails to compile under the default standard, pin it by appending
  `CXXFLAGS += -std=c++14` to `Makefile.config`.
- Boost / glog / gflags link errors usually mean a missing `-dev` package from
  the install line above, not a source edit.

Find the symbol and the file the same way every time: read the first error,
`grep -rn 'OffendingSymbol' src/`, apply the minimal rename or flag, re-run
`make`.

## Train and Verify

Once `caffe.bin` exists, edit the solver, fetch and convert the data, then
train, teeing the log to the exact path the verifier reads:

```bash
cd /app/caffe
# Default solver trains 4000 iters on GPU; the task needs 500 on CPU.
sed -i 's/solver_mode: GPU/solver_mode: CPU/' examples/cifar10/cifar10_quick_solver.prototxt
sed -i 's/max_iter: 4000/max_iter: 500/'       examples/cifar10/cifar10_quick_solver.prototxt
# Snapshot at 500 so cifar10_quick_iter_500.caffemodel is written.
sed -i 's/snapshot: 4000/snapshot: 500/'       examples/cifar10/cifar10_quick_solver.prototxt

./data/cifar10/get_cifar10.sh        # downloads the CIFAR-10 binary
./examples/cifar10/create_cifar10.sh # builds the lmdb + mean file

./build/tools/caffe train \
  --solver=examples/cifar10/cifar10_quick_solver.prototxt \
  2>&1 | tee /app/caffe/training_output.txt
```

`train_quick.sh` works too, but it runs a second solver stage past iteration
500; calling `caffe train` with only the quick solver keeps the run at exactly
500 (the verifier rejects any `Iteration 501`). The quick solver's base model
reaches roughly 70% test accuracy at 4000 iters; at 500 iters expect well above
the 0.45 floor, so a clean run passes.

Sanity-check before declaring done:

```bash
./build/tools/caffe test \
  -model examples/cifar10/cifar10_quick_train_test.prototxt \
  -weights examples/cifar10/cifar10_quick_iter_500.caffemodel \
  -iterations 100
grep -E 'Iteration 500|accuracy =' /app/caffe/training_output.txt | tail
```

## Pitfalls

- **Configuring forever, never building.** The top cause of failure is a
  perfect `Makefile.config` with no binary. Run `make` in the first few
  minutes and let errors drive the fixes.
- **Default solver overshoots 500.** If you leave `max_iter: 4000` or run
  `train_quick.sh`, the log contains `Iteration 501` and the test fails. Set
  `max_iter`, `solver_mode`, and `snapshot` to 500/CPU/500.
- **Missing snapshot.** If `snapshot` never fires at 500, the
  `.caffemodel` is absent. Confirm the solver snapshots at 500 and the file is
  > 100 KB.
- **Wrong tee path.** The log must be `/app/caffe/training_output.txt`
  verbatim; a relative path or another filename fails the checks.
- **Guessing OpenCV/protobuf fixes blind.** Apply the two known patches, but
  for anything else, read the first compiler error and grep for the symbol
  instead of pasting unrelated diffs.
- **Skipping data conversion.** Training needs the lmdb produced by
  `create_cifar10.sh`; running `caffe train` before it fails to open the DB.

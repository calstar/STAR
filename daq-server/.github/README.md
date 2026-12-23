# CI/CD Pipeline Documentation

GitHub Actions for the DAQ server live at the **monorepo root**, not in this
directory. The relevant workflow is
[`.github/workflows/daq-server-ci.yml`](../../.github/workflows/daq-server-ci.yml)
(this `daq-server/.github/` holds only this README).

## Workflow: `daq-server-ci.yml`

Runs on push / PR / manual dispatch. Jobs include:

1. **Web GUI** — `npm run test` (Vitest) and `npm run test:build` (Next.js
   build) in `daq-server/diablo_server/frontend`.
2. **Build** — GCC 12 and Clang 18, **Release** only; Clang is pinned to GCC
   12's libstdc++ (`--gcc-install-dir`) to avoid libstdc++ 14 + C++20
   `<format>`/`<chrono>` breakage.
3. **Code Quality** — TODOs, large files, etc.
4. **Security Scan** — semgrep, secret patterns, unsafe C APIs.
5. **Tests** — CTest, sequencer test, Python tests.
6. **ThreadSanitizer (sequencer)** — the concurrency tests under `-fsanitize=thread`.
7. **Integration Test** — scripted integration (Rust elodin-db, backend, etc.).
8. **Build Summary** — table of all job results.

On a pull request, a first job (**What changed**) sorts the PR's files into C++,
backend, frontend and the daq-viewer image, and each job runs only if its parts
changed. Docs-only changes start no DAQ CI. Anything unrecognised, and every push
to `main`, runs everything.

ASan + UBSan is no longer run in CI. To run it locally, the way the removed job did:

```sh
cmake -S . -B build -DSANITIZE=ON && cmake --build build -j
INTEGRATION_SENSOR_HZ=5 \
ASAN_OPTIONS=detect_leaks=0:abort_on_error=0:halt_on_error=0 \
UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=0 \
  setarch -R bash test/test_integration.sh
grep -nE "runtime error:|ERROR: AddressSanitizer" .tmp/integration_*.log
```

Drive the full stack, not CTest: CTest under ASan/UBSan is clean, but one integration
run was not. UBSan writes to each service's own stderr, so the grep is the result; the
script exiting 0 proves nothing. `setarch -R` (no ASLR) and 5 Hz are both required.

There is no static-analysis job: cppcheck could not fail and clang-tidy had no
compilation database, so both were removed rather than left decorative. Compiler
warnings replaced them — `CMakeLists.txt` sets `-Wall -Wextra -Wpedantic` with
`-Werror=return-type`, so every build job carries them. See `docs/IMPROVEMENTS.md`.

Optional locally: [pre-commit](https://pre-commit.com/)
(`daq-server/.pre-commit-config.yaml`) — not run in CI.

## Setup

### Pre-commit Hooks

Install pre-commit hooks locally (from `daq-server/`):

```bash
./scripts/setup_pre_commit.sh
```

Or manually:

```bash
pip install pre-commit
pre-commit install
```

### Running Locally

Test formatting (run from the **monorepo root**, where `format.sh` lives):

```bash
./format.sh --check
```

Run pre-commit hooks manually:

```bash
pre-commit run --all-files
```

## Configuration

### Build Matrix

The CI builds with:
- **Compilers**: GCC 12, Clang 18 (Clang pinned to GCC 12's libstdc++ in Actions)
- **Build type (CI)**: Release only
- **C++ Standard**: C++20

### Artifacts

Build artifacts are uploaded for Release builds with GCC 12, retained for 7 days.

### Timeouts

- Build: 30 minutes
- Static analysis: 20 minutes
- Code quality: 15 minutes
- Security scan: 20 minutes
- Tests: 30 minutes

## Troubleshooting

### Build Failures

1. Check the build logs for compiler errors
2. Ensure all dependencies are listed in the workflow
3. Verify CMake configuration is correct

### Test Failures

1. Run tests locally: `cd build && ctest --output-on-failure`
2. Check for missing test dependencies
3. Verify test data files are available

## Best Practices

1. **Always run pre-commit hooks locally** before pushing
2. **Fix formatting issues** before committing
3. **Run tests locally** before pushing
4. **Check CI status** before merging PRs
5. **Review security warnings** even if non-fatal

set shell := ["bash", "-euo", "pipefail", "-c"]

blood := `if [ -x "$HOME/.blood/bin/blood" ]; then printf "%s" "$HOME/.blood/bin/blood"; elif [ -x "$HOME/.local/blood/blood" ]; then printf "%s" "$HOME/.local/blood/blood"; else command -v blood; fi`
prefix := env("PREFIX", env("HOME") + "/.local")
exe_name := if os() == "windows" { "bloodpbi.exe" } else { "bloodpbi" }
dylib_ext := if os() == "windows" { "dll" } else if os() == "macos" { "dylib" } else { "so" }
dylib_name := if os() == "windows" { "bloodpbi.dll" } else { "libbloodpbi." + dylib_ext }

default:
    @just --list

check:
    #!/usr/bin/env bash
    set -euo pipefail
    "{{blood}}" check
    status=0
    report=$("{{blood}}" lint 2>&1) || status=$?
    printf '%s\n' "$report"
    if [ "$status" -ne 0 ] || ! grep -qx "ok: 0 lint findings" <<< "$report"; then
        echo "error: blood lint must report no findings, including advice" >&2
        exit 1
    fi
    dead_status=0
    dead_report=$("{{blood}}" lint --dead 2>&1) || dead_status=$?
    printf '%s\n' "$dead_report"
    if [ "$dead_status" -ne 0 ] || ! grep -qx "dead: none (0 definitions, 0 lines)" <<< "$dead_report"; then
        echo "error: blood lint --dead must report 0 dead definitions" >&2
        exit 1
    fi
    "{{blood}}" test
    rm -rf build/win-ir
    "{{blood}}" build --target x86_64-pc-windows-msvc --emit ir bloodpbi.cli.main -o build/win-ir
    rm -rf build/win-ir
    just wasm
    just cabi
    just cli
    just pytest

cli:
    mkdir -p build
    "{{blood}}" build bloodpbi.cli.main -o "build/{{exe_name}}"

cabi:
    mkdir -p build
    "{{blood}}" build bloodpbi.cabi --emit cdylib --emit-header build/bloodpbi.h -o "build/{{dylib_name}}"

wasm:
    mkdir -p build
    "{{blood}}" build bloodpbi.cabi --target wasm32-unknown-unknown --emit cdylib -o build/bloodpbi.wasm

release:
    mkdir -p build
    "{{blood}}" build --release --opt 3 --lto thin bloodpbi.cli.main -o "build/{{exe_name}}"
    "{{blood}}" build --release --opt 3 --lto thin bloodpbi.cabi --emit cdylib --emit-header build/bloodpbi.h -o "build/{{dylib_name}}"
    "{{blood}}" build --release --opt 3 --lto thin bloodpbi.cabi --target wasm32-unknown-unknown --emit cdylib -o build/bloodpbi.wasm

install: release
    mkdir -p "{{prefix}}/bin"
    install -m 755 "build/{{exe_name}}" "{{prefix}}/bin/{{exe_name}}"

dist target="": release
    #!/usr/bin/env bash
    set -euo pipefail
    export LC_ALL=C COPYFILE_DISABLE=1
    host_target="{{target}}"
    if [ -z "$host_target" ]; then
        case "$(uname -sm)" in
            "Darwin arm64") host_target="macos-arm64" ;;
            "Linux x86_64") host_target="linux-x86_64" ;;
            "Linux aarch64") host_target="linux-arm64" ;;
            *) echo "error: unsupported host $(uname -sm), pass target=<name>" >&2; exit 1 ;;
        esac
    fi
    stage="build/dist/bloodpbi-${host_target}"
    rm -rf "$stage"
    mkdir -p "$stage" build/dist
    install -m 755 "build/{{exe_name}}" "$stage/{{exe_name}}"
    cp "build/{{dylib_name}}" build/bloodpbi.h build/bloodpbi.wasm LICENSE README.md "$stage/"
    if [ "$(uname -s)" = "Darwin" ]; then
        strip -x "$stage/{{exe_name}}" "$stage/{{dylib_name}}"
        codesign --force --sign - --timestamp=none "$stage/{{exe_name}}" "$stage/{{dylib_name}}"
        codesign --verify --verbose=2 "$stage/{{exe_name}}" "$stage/{{dylib_name}}"
        "$stage/{{exe_name}}" --help >/dev/null
        tar --uid 0 --gid 0 --no-xattrs -C "$stage" -czf "build/dist/bloodpbi-${host_target}.tar.gz" \
            "{{exe_name}}" "{{dylib_name}}" bloodpbi.h bloodpbi.wasm LICENSE README.md
    else
        strip "$stage/{{exe_name}}" "$stage/{{dylib_name}}"
        "$stage/{{exe_name}}" --help >/dev/null
        tar --owner=0 --group=0 --numeric-owner -C "$stage" -czf "build/dist/bloodpbi-${host_target}.tar.gz" \
            "{{exe_name}}" "{{dylib_name}}" bloodpbi.h bloodpbi.wasm LICENSE README.md
    fi
    rm -rf "$stage"
    printf '%s\n' "build/dist/bloodpbi-${host_target}.tar.gz"

vpax-oracle:
    python3 tests/vpax_oracle.py build

pytest: cabi cli wasm vpax-oracle
    #!/usr/bin/env bash
    set -euo pipefail
    export VPAX_ORACLE_REQUIRED=1
    suites=(
        tests/test_fixture_builders.py
        tests/test_cabi_harness.py
        tests/test_external_judges.py
        tests/test_vpax_judges.py
        tests/test_mit_corpus.py
        tests/test_model_judges.py
        tests/test_result_types.py
        tests/test_m_library.py
        tests/test_phase2_rows.py
        tests/test_parquet_v2.py
        tests/test_arrow_c_stream.py
        tests/test_report_layout_and_audit.py
        tests/test_rdl_paginated.py
        tests/test_pbir_rewrite.py
        tests/test_benchmark_pbixray.py
        tests/test_benchmark_large_corpus.py
        tests/test_probe_estate.py
        tests/test_build_wheel.py
    )
    if command -v uv >/dev/null 2>&1; then
        uv run --with pytest --with duckdb --with fsspec --with pyarrow --with polars --with xpress9 --with pbixray pytest -v "${suites[@]}"
    else
        python3 -m pytest -v "${suites[@]}"
    fi

bench: release
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v uv >/dev/null 2>&1; then
        uv run --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_pbixray.py
    else
        python3 tests/benchmark_pbixray.py
    fi

bench-large *args="": release
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v uv >/dev/null 2>&1; then
        uv run --with duckdb --with polars --with pyarrow --with pbixray python3 tests/benchmark_large_corpus.py {{args}}
    else
        python3 tests/benchmark_large_corpus.py {{args}}
    fi

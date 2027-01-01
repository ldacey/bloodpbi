# bloodpbi

`bloodpbi` is an MIT-licensed pure-Blood (`v0.0.30`) Power BI decoder, VertiPaq and report auditor, expression extractor, Apache Arrow and Parquet V2 exporter, TMDL converter, C11 shared library, and freestanding WebAssembly module. Python in `tests/` is the external differential test harness only and must never become a shipped runtime package (see [docs/architecture.md](docs/architecture.md) for architecture decisions).

## Rules

1. **License Firewall (`MIT` only):**
   - Check `docs/license_audit.json` before consulting any external specification or repository, and never open, read, copy, vendor, or link GPL, LGPL, AGPL, MPL, or SSPL code (`coderforlife/ms-compress` is GPLv3).
   - Implement XPress9 strictly from Microsoft's MIT `microsoft/Extensible-Storage-Engine` (`dev/ese/src/_xpress9`) and `[MS-XCA]` specifications, DataMashup from `[MS-QDEFF]`, and Paginated Reports from `[MS-RDL]`.

2. **Capability and Freestanding Wasm Purity (`caps: []`):**
   - Every core package (`pkg/model`, `pkg/mquery`, `pkg/mashup`, `pkg/dataflow`, `pkg/tmsl`, `pkg/tmdl`, `pkg/pbir`, `pkg/rdl`, `pkg/xpress9`, `pkg/abf`, `pkg/vertipaq`, `pkg/audit`, `pkg/export`, `pkg/frontend`) MUST declare `caps: []` and `test_caps: []` with no `ffi:` block (`pkg/vertipaq` must not depend on `bsqlite`, which requires host capabilities, whereas `zip`, `xml`, and `arrow` declare `caps: []`).
   - Only `pkg/cabi` declares `ffi: Ffi { symbols: ["bloodpbi_*", "bpbi_arrow_cb_*"], common: Link { c_sources: ["src/arrow_c_abi.c"] } }` while keeping `caps: []`, freestanding C11 (`<stddef.h>` and `<stdint.h>` only), and zero `std.Unsafe`.
   - Only `pkg/cli` declares host capabilities (`caps: [.Fs, .Stdio, .Env]`), and `just wasm` must always succeed with zero WebAssembly imports.

3. **Blood `v0.0.30` Idioms, Safety, and Finish Gate:**
   - Mark cross-package items `pub` and module-local helpers `priv`, and keep `blood-lint.json` (`{"lexicon": true}`) clean with zero lint findings (including advice) and zero dead definitions (`blood lint` and `blood lint --dead`).
   - Use `@derive(Copy)` (not `copy struct`), `let x = 0` (not `let mut`), `loop (i: u64 = 0) { ... continue(i + 1) }` (not `recur`), `.len()` (not `.len`), `.Some(x)` / `.None` / `.Ok(x)` / `.Err(e)`, `to_u64()` / `to_i64()` / `to_u8()` (not `as`), `//` and `///` only (`/* */` is refused), and no `dbg(...)` in library packages.
   - Enforce bounded memory and forward loop progress on untrusted binary inputs, failing closed with typed errors on truncated, overlapping, or oversized data.
   - Use `std` and the packages in `package.lock` before writing a helper (`std.json` for JSON output and layout, `zip`, `xml`, `arrow`), and check with `blood map --sig '<pattern>'` first.
   - Inner loop: `blood check`, `blood lint --dead`, `blood test`, and `blood test --seeds 0:64`. Finish gate: `just check` (covers check, lint, dead-code check, native tests, `wasm`, `cabi`, `cli`, and `pytest`).

4. **Commits:**
   - Follow [CONTRIBUTING.md](CONTRIBUTING.md): bare Conventional Commits without scopes (`feat:`, `fix:`, `perf:`, `refactor:`, `docs:`, `test:`, `chore:`), under 72 characters with no trailing period.

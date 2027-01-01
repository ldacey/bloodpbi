# Contributing

## Checks and Tests

Before opening a pull request or pushing, run the full check gate from the repository root:

```bash
just check
```

`just check` runs every verification tier in order:

| Tier | Command | Requirements |
| --- | --- | --- |
| Typecheck and lint | `blood check && blood lint --dead` | Blood `v0.0.30` (`blood-lint.json` enforces zero findings and zero dead definitions) |
| Unit and property | `blood test` (`blood test --seeds 0:64` for multi-seed sweeps) | Blood `v0.0.30` |
| Freestanding Wasm | `just wasm` | Clang 16+ (`wasm32-unknown-unknown`, zero host imports) |
| Native targets | `just cabi && just cli` | Clang 16+ (Clang 18+ or Apple Clang 17+ on Linux arm64 and macOS arm64) |
| Differential tests | `just pytest` | `uv` (or Python `pytest` with `duckdb`, `polars`, `pyarrow`, `xpress9`, `pbixray`), Node.js, and `.NET` (SDK, or `.NET` runtime with Docker to cache `Dax.Vpax` under `.cache/vpax-oracle/`) |

When changing hot decoders or exporters (`pkg/xpress9`, `pkg/abf`, `pkg/vertipaq`, `pkg/export`, or `pkg/cabi`), run `just bench` to check release throughput and resident memory.

## Boundaries and Licensing

- Core packages (`pkg/model` through `pkg/frontend`) declare `caps: []` and `test_caps: []` with no `ffi:` block. Only `pkg/cabi` exports C11 and WebAssembly symbols (`caps: []`, zero `std.Unsafe`), and only `pkg/cli` uses host capabilities.
- `bloodpbi` is MIT-only (`docs/license_audit.json`). Never open, copy, vendor, or link GPL, LGPL, AGPL, MPL, or SSPL code.
- Keep documentation headings short and prose direct, with no promotional phrasing.

## Branches and History

Keep commit history linear. Rebase feature branches onto `main` (`git rebase main`) and integrate without merge commits.

## Commit Messages

This repository uses [Conventional Commits](https://www.conventionalcommits.org/) without scopes:

```text
<type>: <description>

- <optional bullet, only when needed>
```

- Write the subject under 72 characters with no trailing period.
- Skip bullets for most commits. Add at most two single-line bullets (lowercase start, no trailing period) only for context that does not fit in the subject.
- A `!` before `:` marks a breaking change.

```text
feat: stream Arrow IPC over stdout with --out -
fix: ignore row-number columns in semantic model diff
perf: retain ABF tail window across multi-table exports
feat!: remove legacy stream flag
```

### Types

| Type | Use |
| --- | --- |
| `feat` | New feature or format support. |
| `fix` | Bug fix. |
| `refactor` | Code restructuring with unchanged behavior. |
| `perf` | Performance or memory improvement. |
| `test` | New or updated tests. |
| `docs` | Documentation change. |
| `build` | Build script or toolchain change. |
| `ci` | Continuous integration configuration change. |
| `chore` | Maintenance that does not fit another type. |

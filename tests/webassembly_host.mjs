import { readFileSync, writeSync } from "node:fs";
import { basename } from "node:path";

const RESIZE_OFFSET = 1000;

const BATCH_ROWS = 0n;
const HANDLE_BYTES = 8;

const [modulePath, artifactPath, tableName, format] = process.argv.slice(2);
const { exports } = new WebAssembly.Instance(new WebAssembly.Module(readFileSync(modulePath)), {});
exports.__wasm_call_ctors?.();

function allocate(byteCount) {
  const pointer = exports.blood_alloc(byteCount, 16) >>> 0;
  if (pointer === 0) throw new Error(`cannot allocate ${byteCount} bytes`);
  return pointer;
}

function copyIn(bytes) {
  const pointer = allocate(bytes.length);
  new Uint8Array(exports.memory.buffer, pointer, bytes.length).set(bytes);
  return [pointer, bytes.length];
}

function writeOutput(bytes) {
  let writtenBytes = 0;
  while (writtenBytes < bytes.length) {
    writtenBytes += writeSync(1, bytes, writtenBytes);
  }
}

function copyText(text) {
  return copyIn(Buffer.from(text));
}

function fillBuffer(functionName, ...inputs) {
  let outputBytes = 1;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const output = allocate(outputBytes);
    const returnCode = Number(exports[functionName](...inputs, output, outputBytes));
    if (returnCode >= 0) {
      const result = Buffer.from(new Uint8Array(exports.memory.buffer, output, returnCode));
      exports.blood_free(output, outputBytes);
      return result;
    }
    if (returnCode >= -RESIZE_OFFSET) throw new Error(`${functionName} returned ${returnCode}`);
    exports.blood_free(output, outputBytes);
    outputBytes = -returnCode - RESIZE_OFFSET;
  }
  throw new Error(`${functionName} asked for a larger buffer again`);
}

function streamTable(name, input) {
  const handlePointer = allocate(HANDLE_BYTES);
  const returnCode = Number(
    exports.bloodpbi_table_stream_open(
      ...name, 0, 0, ...input, ...copyText(tableName), 0, 0, ...copyText(format), BATCH_ROWS, handlePointer, HANDLE_BYTES,
    ),
  );
  if (returnCode !== HANDLE_BYTES) throw new Error(`bloodpbi_table_stream_open returned ${returnCode}`);

  const handle = new DataView(exports.memory.buffer).getBigUint64(handlePointer, true);
  for (;;) {
    const chunk = fillBuffer("bloodpbi_table_stream_next_into", handle, ...input);
    if (chunk.length === 0) break;
    writeOutput(chunk);
  }
  if (exports.bloodpbi_table_stream_close(handle) !== 0) throw new Error("bloodpbi_table_stream_close failed");
}

const name = copyText(basename(artifactPath));
const input = copyIn(readFileSync(artifactPath));
if (tableName === undefined) {
  writeOutput(fillBuffer("bloodpbi_inspect_bytes_into", ...name, 0, 0, ...input));
} else if (tableName === "--inspect") {
  const hint = format ? copyText(format) : [0, 0];
  writeOutput(fillBuffer("bloodpbi_inspect_bytes_into", ...name, ...hint, ...input));
} else if (tableName === "--expressions") {
  const hint = format ? copyText(format) : [0, 0];
  writeOutput(fillBuffer("bloodpbi_expressions_jsonl_into", ...name, ...hint, ...input));
} else if (tableName === "--convert-bim") {
  const hint = format ? copyText(format) : [0, 0];
  writeOutput(fillBuffer("bloodpbi_convert_bim_into", ...name, ...hint, ...input));
} else if (tableName === "--vpax") {
  writeOutput(fillBuffer("bloodpbi_export_vpax_into", ...name, 0, 0, ...input));
} else if (tableName === "--rewrite-pbir") {
  const mapBytes = copyIn(readFileSync(format));
  writeOutput(fillBuffer("bloodpbi_rewrite_pbir_json_into", ...input, ...mapBytes));
} else {
  streamTable(name, input);
}

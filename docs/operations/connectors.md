# Connector maintenance

Connectors are trust boundaries between configuration, external systems, and the internal dataset contract.

## Configuration

Validate host, port, timeout, schema, table identifiers, credential references, and incremental-read arguments before loading drivers or opening connections. Defaults are part of the contract and should be validated too.

## Resource lifecycle

Cursors and connections must close on success and on exceptions. Incremental readers should not leak cursors when iteration stops early. Transaction-capable paths should expose explicit commit/rollback behavior rather than relying on driver-specific surprises.

Local CSV and Excel sources are reopened through a non-blocking, no-follow file descriptor immediately before parsing and accepted only when descriptor metadata identifies a regular file. This closes the gap between directory discovery and parsing: a source swapped for a symlink, FIFO, device, or other special file is rejected instead of being followed or blocking a worker.

The CDC mutation demo accepts only a finite positive `--interval`. Its cursor
and source connection are closed when the worker is interrupted or exits with
an error, so repeated demonstrations do not accumulate abandoned sessions. At
startup it selects candidates in stable inventory-ID order and admits at most
10,000 rows. It aborts instead of retaining an unexpectedly large source table
for the lifetime of the worker; narrow the demo dataset before retrying.

## Incremental reads

Treat `since` and cursor-column configuration as a pair. Reject incomplete combinations. Apply filtering before limits so previews do not silently skip eligible rows. Preserve numeric and timestamp precision across extraction and loading.

PostgreSQL and SQL Server incremental reads return rows in ascending cursor order. This makes bounded batches deterministic and lets callers advance a watermark from the last row rather than depending on a database's unspecified scan order. A cursor used with a limit must be unique as well as monotonic; otherwise rows tied at the batch boundary require a compound cursor that the current connector API does not yet provide.

Incremental watermarks are read through an open file descriptor with a 1 MiB
hard budget. The loader rechecks the descriptor type and stops if the file
grows past that budget while it is being read, so path replacement or a
concurrent writer cannot turn a small preflight check into an unbounded read.
It also compares the descriptor's identity, size, and change timestamps before
and after reading, rejecting in-place rewrites instead of accepting a mixed
watermark snapshot. The atomic writer applies the same limit to the serialized
UTF-8 file and leaves the previous watermark in place if the update exceeds it.

## Runtime read budgets

PostgreSQL and SQL Server table reads materialize their result for the connector
API, so the driver boundary enforces a hard 100,000-row budget even when the
caller omits `limit` or requests a larger value. The connector asks for one
sentinel row beyond the effective budget and fails explicitly if it is present.
The same effective limit is pushed into PostgreSQL `LIMIT` and SQL Server `TOP`,
so the database and driver do not have to produce an otherwise unbounded result
before the client-side sentinel check runs.
Use a smaller `limit`, an incremental cursor, or a streaming pipeline for larger
extracts; do not raise the in-process budget to turn a batch API into a bulk
transport.

CSV and Excel reads enforce the same 100,000-row materialization ceiling. An
unbounded snapshot, an oversized requested limit, or an incremental scan reads
at most one sentinel row beyond that ceiling and then fails explicitly. Split
larger drop files or move them to a streaming/bulk ingestion path instead of
letting a local parsing worker consume memory without a bound.

The U8 `status` command applies a separate 10,000-table discovery budget when
enumerating `raw_u8__*` ODS tables. It orders names before requesting one
sentinel row beyond the budget, then refuses an oversized catalog instead of
materializing every table and issuing an unbounded sequence of count queries.
Archive obsolete raw tables or narrow the catalog before retrying; increasing
the process memory allowance does not change this operational limit.
`dm-u8 status` exits with status 1 when the warehouse cannot be reached or a
catalog or count query fails. Local watermarks and any counts printed before
the error are partial results, not evidence of a successful status check.

U8 source column names and StarRocks catalog table names remain untrusted
metadata at the SQL boundary. DDL, inserts, truncation, and status count queries
validate identifiers before quoting them; catalog filters use bound values.
Unsafe control characters, backticks, or unexpected `raw_u8__*` names abort the
affected operation before the metadata can alter SQL structure or terminal
output.

## Introspection

Introspection should agree with the later read path about schema qualification, dataset naming, and ambiguous files. A dataset advertised during onboarding should be readable with the same logical name.

PostgreSQL and SQL Server metadata reads enforce a 10,000-row budget at the
driver boundary for table, primary-key, and per-table column queries. The
connectors request one sentinel row beyond that budget and fail explicitly when
it is present, while still closing the cursor and connection. An over-budget
schema should be narrowed before retrying instead of being materialized into the
onboarding process.

## Tests

Use fake drivers to assert that malformed configuration fails before driver access. Add regression tests for identifier quoting, cleanup, schema qualification, cursor boundaries, and ambiguous file names.

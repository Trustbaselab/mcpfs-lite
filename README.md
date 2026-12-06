# mcpfs-lite

**Expose any MCP server as a real directory tree — on Windows, macOS, and Linux. No FUSE, no Rust, no root.**

[OpenAI's mcpfs](https://github.com/openai/mcpfs) turns MCP servers into a read-only
filesystem, mounted with Linux FUSE. That is elegant, and it requires Linux, a Rust
toolchain, and access to `/dev/fuse`.

`mcpfs-lite` takes the same idea and writes a **real directory** instead of mounting
one. It runs on any platform with Python 3.8+:

```
mcpfs-lite/
  tools/           # one executable per MCP tool
  resources/       # one file per MCP resource
  skills/          # one directory per skill, with SKILL.md
  index.json       # catalog + SHA-256 of every entry
```

An agent that can run `ls`, `cat`, and a shell command can use it. No MCP client
library, no protocol implementation, no dependencies.

---

## Why this exists

`mcpfs` answers "how does an agent that only knows shell commands reach an MCP server?"
Our answer keeps the same shape but adds one thing the filesystem mount cannot:
**every artifact carries a SHA-256 you can recompute.**

That matters for data, not just tools. If a tool returns a price, a limit, or a
regulation, a plain mount gives you text. This gives you text **and a hash of that
exact text**, recorded in `index.json` at export time. Changing one byte breaks the
hash:

```bash
python3 mcpfs_lite.py verify ./mcpfs-lite
```

```
tools/get_policy            OK
resources/cbam-timeline     MISMATCH  expected 3f2a... got 8b1c...
```

The filesystem is the interface. The hash is the guarantee.

---

## Install

No dependencies. Python 3.8+ standard library only.

```bash
curl -O https://raw.githubusercontent.com/Trustbaselab/mcpfs-lite/main/mcpfs_lite.py
```

Or copy the single file into your project. It is one file by design — a mounted
tool should not need `pip install` to exist.

---

## Export a server

```bash
python3 mcpfs_lite.py export https://trustbaselab.com/mcp --out ./tb
```

```
Exported 66 tools, 0 resources, 0 skills -> ./tb
Elapsed 1.2s
Catalog: ./tb/index.json
```

With a bearer token over HTTPS:

```bash
python3 mcpfs_lite.py export https://host.example/mcp --out ./mcp \
  --bearer-token-env MCP_TOKEN
```

Transport is Streamable HTTP. A local stdio server is not supported yet — see
[Limitations](#limitations).

---

## Use it

```bash
ls ./tb/tools | head
./tb/tools/get_policy --id rcb-pol-001
./tb/tools/query_grades --json '{"limit": 3}'
cat ./tb/tools/get_policy/README.md
```

Each tool is an executable script plus a sibling manual:

```
tools/get_policy            # executable
tools/get_policy/README.md  # the tool's own description, rendered
```

`--help` prints the tool's parameters derived from its `inputSchema`:

```bash
./tb/tools/query_companies --help
```

```
query_companies — Search Companies & Capacity Projects

Options:
  --region TEXT        Filter by region
  --limit INTEGER      Max rows (default 20, cap 200)
  --language TEXT      zh | en

Or pass raw JSON:
  --json '{"region": "山西", "limit": 5}'
```

---

## Verify

Every entry's SHA-256 is recorded in `index.json` at export time.

```bash
python3 mcpfs_lite.py verify ./tb
```

Recomputes each tool script, resource file, and skill file. Exits non-zero on any
mismatch.

**This catches:**
- a file edited after export
- a tool script replaced by another process
- a partial write

**It does not catch:**
- a remote server that changed its answer since export (re-export to update)
- a malicious server that served different bytes than it hashed (record both)

---

## What gets written

For a server advertising a `do_stuff` tool, a `foo://a/b` resource, and a `demo` skill:

```
mcpfs-lite/
  index.json
  tools/do_stuff
  tools/do_stuff/README.md
  resources/foo/a/b
  skills/demo/SKILL.md
```

`index.json`:

```json
{
  "generated_at": "2026-12-06T20:15:00+08:00",
  "endpoint": "https://trustbaselab.com/mcp",
  "protocol_version": "2025-06-18",
  "counts": {"tools": 66, "resources": 0, "skills": 0},
  "entries": [
    {
      "path": "tools/get_policy",
      "kind": "tool",
      "name": "get_policy",
      "sha256": "9c1f...",
      "bytes": 412
    }
  ]
}
```

---

## Limitations

- **Streamable HTTP only.** stdio transport is not implemented. Most remote MCP
  servers use Streamable HTTP, so this covers the common case.
- **Export, not mount.** The tree is a snapshot. Re-run `export` to refresh. A real
  mount would show live server state; this shows what the server said at export time.
  For a data source that is a feature — the hash pins the snapshot.
- **Tool calls are live.** `./tools/get_policy --id x` calls the server right now, it
  does not replay the export. Only the scripts and resources are pinned.
- **No `search` file.** mcpfs provides a `search` helper; this does not. Use `grep`.
- **Skills require the server to expose `skill://` resources.** If it does not, the
  `skills/` directory is empty. It is not inferred from the tool list.

---

## Relation to mcpfs

| | mcpfs (OpenAI) | mcpfs-lite |
|---|---|---|
| Platform | Linux only | Windows / macOS / Linux |
| Requirement | Rust, FUSE, `/dev/fuse` | Python 3.8+ |
| Mechanism | FUSE mount | Real directory |
| Live vs snapshot | Live | Snapshot per export |
| Integrity | SHA-256 verified on open | SHA-256 recorded in index, `verify` command |
| Tool invocation | Shell command | Shell command |

They are complementary. On Linux with FUSE, use mcpfs. Everywhere else, or when you
need a pinned snapshot with hashes, use this.

---

## License

Apache-2.0 · Trustbase Lab

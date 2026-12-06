#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mcpfs-lite — expose an MCP server as a real directory tree.

Cross-platform counterpart to OpenAI's mcpfs (which needs Linux + FUSE + Rust).
Writes a snapshot directory: tools/, resources/, skills/, index.json with SHA-256
of every artifact.

Usage:
    python3 mcpfs_lite.py export <endpoint> --out <dir> [--bearer-token-env VAR]
    python3 mcpfs_lite.py verify <dir>
    python3 mcpfs_lite.py info   <dir>

Python 3.8+, standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import ssl
import stat
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
UA = 'mcpfs-lite/1.0'
PROTOCOL = '2025-06-18'
TIMEOUT = 45


# ---------------------------------------------------------------- HTTP layer
class McpClient:
    """Minimal MCP Streamable HTTP client."""

    def __init__(self, endpoint, bearer_token=None, timeout=TIMEOUT):
        self.endpoint = endpoint
        self.token = bearer_token
        self.timeout = timeout
        self.session_id = None
        self.next_id = 0
        self.ctx = ssl.create_default_context()

    def _headers(self):
        h = {
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'User-Agent': UA,
        }
        if self.token:
            h['Authorization'] = 'Bearer ' + self.token
        if self.session_id:
            h['Mcp-Session-Id'] = self.session_id
        return h

    @staticmethod
    def _parse(raw):
        raw = (raw or '').strip()
        if not raw:
            return None
        if raw.startswith('{'):
            return json.loads(raw)
        best = None
        for line in raw.split('\n'):
            line = line.strip()
            if line.startswith('data:'):
                payload = line[5:].strip()
                if payload.startswith('{'):
                    try:
                        best = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
        return best

    def call(self, method, params=None):
        self.next_id += 1
        body = {'jsonrpc': '2.0', 'id': self.next_id, 'method': method}
        if params is not None:
            body['params'] = params
        data = json.dumps(body).encode('utf-8')
        req = urllib.request.Request(self.endpoint, data=data,
                                     headers=self._headers(), method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                sid = r.headers.get('Mcp-Session-Id')
                if sid:
                    self.session_id = sid
                parsed = self._parse(r.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            body_txt = e.read().decode('utf-8', 'replace')[:400]
            raise RuntimeError('HTTP %s on %s: %s' % (e.code, method, body_txt))
        if parsed is None:
            raise RuntimeError('empty response on %s' % method)
        if 'error' in parsed:
            err = parsed['error']
            raise RuntimeError('MCP error on %s: %s' % (method, err.get('message') or err))
        return parsed.get('result')

    def initialize(self):
        res = self.call('initialize', {
            'protocolVersion': PROTOCOL,
            'capabilities': {},
            'clientInfo': {'name': 'mcpfs-lite', 'version': '1.0'},
        })
        return res or {}

    def list_tools(self):
        out, cursor = [], None
        while True:
            params = {'cursor': cursor} if cursor else {}
            res = self.call('tools/list', params) or {}
            out.extend(res.get('tools') or [])
            cursor = res.get('nextCursor')
            if not cursor:
                break
        return out

    def list_resources(self):
        out, cursor = [], None
        while True:
            params = {'cursor': cursor} if cursor else {}
            res = self.call('resources/list', params) or {}
            out.extend(res.get('resources') or [])
            cursor = res.get('nextCursor')
            if not cursor:
                break
        return out

    def read_resource(self, uri):
        res = self.call('resources/read', {'uri': uri}) or {}
        return res.get('contents') or []


# ---------------------------------------------------------------- helpers
def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def safe_relpath(uri):
    m = re.match(r'^([a-zA-Z0-9+.-]+)://(.*)$', uri)
    if not m:
        return 'resources/' + re.sub(r'[^A-Za-z0-9._-]', '_', uri)
    scheme, rest = m.group(1), m.group(2).lstrip('/')
    if scheme in ('skill', 'skills'):
        return 'skills/' + rest
    return 'resources/' + scheme + '/' + rest


def safe_filename(name):
    return re.sub(r'[^A-Za-z0-9._-]', '_', name or '') or 'unnamed'


def write_file(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


def make_executable(path):
    try:
        mode = os.stat(path).st_mode
        os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except Exception:
        pass


RUNTIME = '''
import json, os, ssl, sys, urllib.request, urllib.error

ENDPOINT = @@ENDPOINT@@
TOOL = @@TOOL@@
TOKEN_ENV = @@TOKEN_ENV@@
DESC = @@DESC@@
SCHEMA = json.loads(r"""@@SCHEMA@@""")


def usage():
    print("%s - %s" % (TOOL, DESC))
    print()
    print("Options:")
    props = SCHEMA.get("properties") or {}
    req = set(SCHEMA.get("required") or [])
    if not props:
        print("  (no parameters)")
    for k, v in props.items():
        t = v.get("type", "any")
        flag = "--" + k.replace("_", "-")
        d = (v.get("description") or "").replace("\\n", " ")
        mark = "*" if k in req else " "
        print("  %s %-22s %-9s %s" % (mark, flag, t, d))
    print()
    print("Or pass raw JSON:  %s --json '{...}'" % os.path.basename(sys.argv[0]))


def parse_args(argv):
    if not argv or argv[0] in ("-h", "--help"):
        return None
    args = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            i += 1
            if i >= len(argv):
                raise ValueError("--json needs a value")
            return json.loads(argv[i])
        if not a.startswith("--"):
            raise ValueError("unknown argument: %s" % a)
        key = a[2:].replace("-", "_")
        i += 1
        if i >= len(argv):
            raise ValueError("%s needs a value" % a)
        val = argv[i]
        prop = (SCHEMA.get("properties") or {}).get(key) or {}
        typ = prop.get("type")
        if typ == "integer":
            try:
                val = int(val)
            except ValueError:
                pass
        elif typ == "number":
            try:
                val = float(val)
            except ValueError:
                pass
        elif typ == "boolean":
            val = str(val).lower() in ("1", "true", "yes", "y")
        args[key] = val
        i += 1
    return args


def parse_response(raw):
    raw = (raw or "").strip()
    if raw.startswith("{"):
        return json.loads(raw)
    best = None
    for line in raw.split("\\n"):
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload.startswith("{"):
                best = payload
    if best is None:
        raise ValueError("no JSON in response")
    return json.loads(best)


def main(argv):
    args = parse_args(argv)
    if args is None:
        usage()
        return 0
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": TOOL, "arguments": args}}
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               "User-Agent": "mcpfs-lite/1.0"}
    token = os.environ.get(TOKEN_ENV) if TOKEN_ENV else None
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45,
                                    context=ssl.create_default_context()) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        sys.stderr.write("HTTP %s: %s\\n" % (e.code, e.read().decode("utf-8", "replace")[:300]))
        return 1
    except Exception as e:
        sys.stderr.write("request failed: %s\\n" % e)
        return 1
    try:
        parsed = parse_response(raw)
    except Exception:
        print(raw)
        return 0
    if "error" in parsed:
        sys.stderr.write(json.dumps(parsed["error"], ensure_ascii=False, indent=2) + "\\n")
        return 1
    result = parsed.get("result") or {}
    for block in (result.get("content") or []):
        if block.get("type") == "text":
            print(block.get("text") or "")
        else:
            print(json.dumps(block, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except ValueError as e:
        sys.stderr.write(str(e) + "\\n")
        sys.exit(2)
'''


def render_tool_script(tool, endpoint, token_env):
    schema = tool.get('inputSchema') or {'type': 'object', 'properties': {}}
    body = RUNTIME
    body = body.replace('@@ENDPOINT@@', repr(endpoint))
    body = body.replace('@@TOOL@@', repr(tool.get('name', '')))
    body = body.replace('@@TOKEN_ENV@@', repr(token_env or ''))
    body = body.replace('@@DESC@@', repr(tool.get('description') or ''))
    body = body.replace('@@SCHEMA@@', json.dumps(schema, ensure_ascii=False))
    header = ('#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n'
              '"""Call MCP tool %s on %s via mcpfs-lite.\n\n'
              'Generated by mcpfs-lite. Re-export instead of editing.\n"""\n'
              % (tool.get('name', ''), endpoint))
    return header + body


# ---------------------------------------------------------------- commands
def cmd_export(args):
    token = os.environ.get(args.bearer_token_env) if args.bearer_token_env else None
    t0 = time.time()
    client = McpClient(args.endpoint, bearer_token=token)
    client.initialize()

    tools = client.list_tools()
    try:
        resources = client.list_resources()
    except Exception:
        resources = []

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)

    entries = []
    counts = {'tools': 0, 'resources': 0, 'skills': 0}

    for t in tools:
        name = safe_filename(t.get('name') or 'unnamed')
        path = os.path.join(out, 'tools', name)
        rel = os.path.relpath(path, out).replace(os.sep, '/')
        data = render_tool_script(t, args.endpoint, args.bearer_token_env).encode('utf-8')
        write_file(path, data)
        make_executable(path)
        entries.append({'path': rel, 'kind': 'tool', 'name': t.get('name'),
                        'sha256': sha256_bytes(data), 'bytes': len(data)})
        man = '# %s\n\n%s\n\n## inputSchema\n\n```json\n%s\n```\n' % (
            name, t.get('description') or '',
            json.dumps(t.get('inputSchema') or {}, ensure_ascii=False, indent=2))
        mdata = man.encode('utf-8')
        mpath = os.path.join(out, 'tools', name + '.md')
        write_file(mpath, mdata)
        mrel = os.path.relpath(mpath, out).replace(os.sep, '/')
        entries.append({'path': mrel, 'kind': 'manual', 'name': t.get('name'),
                        'sha256': sha256_bytes(mdata), 'bytes': len(mdata)})
        counts['tools'] += 1

    for r in resources:
        uri = r.get('uri') or ''
        try:
            contents = client.read_resource(uri)
        except Exception as e:
            sys.stderr.write('  warn: resource %s failed: %s\n' % (uri, str(e)[:80]))
            continue
        for c in contents:
            if 'text' in c:
                data = (c.get('text') or '').encode('utf-8')
            elif 'blob' in c:
                try:
                    import base64
                    data = base64.b64decode(c['blob'])
                except Exception:
                    data = (c.get('blob') or '').encode('utf-8')
            else:
                data = json.dumps(c, ensure_ascii=False).encode('utf-8')
            rel = safe_relpath(uri)
            write_file(os.path.join(out, rel.replace('/', os.sep)), data)
            kind = 'skill' if rel.startswith('skills/') else 'resource'
            entries.append({'path': rel, 'kind': kind, 'uri': uri,
                            'sha256': sha256_bytes(data), 'bytes': len(data)})
            counts['skills' if kind == 'skill' else 'resources'] += 1

    index = {
        'generated_at': datetime.now(TZ).strftime('%Y-%m-%dT%H:%M:%S+08:00'),
        'endpoint': args.endpoint,
        'protocol_version': PROTOCOL,
        'generator': 'mcpfs-lite/1.0',
        'counts': counts,
        'entries': entries,
    }
    ipath = os.path.join(out, 'index.json')
    write_file(ipath, json.dumps(index, ensure_ascii=False, indent=2).encode('utf-8'))

    print('Exported %d tools, %d resources, %d skills -> %s'
          % (counts['tools'], counts['resources'], counts['skills'], out))
    print('Elapsed %.1fs' % (time.time() - t0))
    print('Catalog: %s' % ipath)
    return 0


def _load_index(root):
    p = os.path.join(root, 'index.json')
    if not os.path.isfile(p):
        sys.stderr.write('ERROR: no index.json in %s\n' % root)
        return None
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def cmd_verify(args):
    root = os.path.abspath(args.dir)
    index = _load_index(root)
    if index is None:
        return 2
    entries = index.get('entries') or []
    bad = missing = ok = 0
    for e in entries:
        p = os.path.join(root, e['path'].replace('/', os.sep))
        if not os.path.isfile(p):
            print('  %-44s MISSING' % e['path'])
            missing += 1
            continue
        with open(p, 'rb') as f:
            actual = sha256_bytes(f.read())
        if actual == e.get('sha256'):
            ok += 1
        else:
            print('  %-44s MISMATCH %s != %s'
                  % (e['path'], str(e.get('sha256'))[:12], actual[:12]))
            bad += 1
    print()
    print('Verified %d entries: %d ok, %d mismatch, %d missing'
          % (len(entries), ok, bad, missing))
    if bad or missing:
        return 1
    print('All hashes match.')
    return 0


def cmd_info(args):
    root = os.path.abspath(args.dir)
    index = _load_index(root)
    if index is None:
        return 2
    print('mcpfs-lite export')
    print('  endpoint   %s' % index.get('endpoint'))
    print('  generated  %s' % index.get('generated_at'))
    print('  generator  %s' % index.get('generator'))
    c = index.get('counts') or {}
    print('  tools      %d' % c.get('tools', 0))
    print('  resources  %d' % c.get('resources', 0))
    print('  skills     %d' % c.get('skills', 0))
    print('  entries    %d' % len(index.get('entries') or []))
    return 0


def main():
    ap = argparse.ArgumentParser(prog='mcpfs-lite',
                                 description='Expose an MCP server as a real directory tree.')
    sub = ap.add_subparsers(dest='cmd', required=True)

    pe = sub.add_parser('export', help='export a server to a directory')
    pe.add_argument('endpoint')
    pe.add_argument('--out', required=True)
    pe.add_argument('--bearer-token-env', default=None)
    pe.set_defaults(func=cmd_export)

    pv = sub.add_parser('verify', help='recompute SHA-256 for every entry')
    pv.add_argument('dir')
    pv.set_defaults(func=cmd_verify)

    pi = sub.add_parser('info', help='show export metadata')
    pi.add_argument('dir')
    pi.set_defaults(func=cmd_info)

    args = ap.parse_args()
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())

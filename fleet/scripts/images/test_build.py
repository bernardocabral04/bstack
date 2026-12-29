"""Small offline checks for the two private image recipes."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import build
import with_t3

FLEET = "a" * 64
PROFILE = "sha256:" + "b" * 64
SAMPLE = '''//go:build linux

// Package x has a doc comment.
package x

import "fmt" // trailing

/* block
   comment */
var s = "// not a comment /* nor this */"
var r = '"'
var e = "quote \\" // still string"
var raw = `keep
	// this indentation and comment`

func F() {
	fmt.Println(s, r, e, raw) /* inline */ // end
}
'''


def go_available():
    return shutil.which("go") is not None


@unittest.skipUnless(go_available(), "go not installed")
class SourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = build.source()
        cls.sources = json.loads(cls.raw)

    def test_exact_go_file_set(self):
        s = self.sources
        self.assertIn("go.sum", s)
        self.assertIn("internal/store/helper.py", s)
        self.assertIn("examples/fleet.yaml", s)
        # The native executor is compiled into cmd/fleet; the old fixed list missed it.
        self.assertTrue(any(p.startswith("executor/") for p in s))
        self.assertFalse(any(p.endswith("_test.go") for p in s))
        # Only files built for linux/amd64.
        self.assertNotIn("internal/fleet/lock_other.go", s)
        self.assertNotIn("executor/resources_darwin.go", s)

    def test_compaction_keeps_lines(self):
        for name in self.sources:
            if name.endswith(".go"):
                original = (build.ROOT / name).read_text()
                self.assertEqual(self.sources[name].count("\n"), original.count("\n"), name)

    def test_roundtrip_and_pins(self):
        scripts = dict(build.build(self.raw, "0.2.0-rc27", FLEET, PROFILE, limit=1 << 20))
        self.assertEqual(set(scripts), {"anthropic", "openai"})
        for name, script in scripts.items():
            with self.subTest(provider=name), tempfile.TemporaryDirectory() as d:
                for pin in (FLEET, PROFILE, build.DEST[name], "0.2.0-rc27", hashlib.sha256(self.raw).hexdigest()):
                    self.assertIn(pin.encode(), script)
                self.assertIn(b"FLEET_INSTALLED 0.2.0-rc27 ", script)
                self.assertIn(b'-ldflags="-s -w -buildid="', script)
                subprocess.run([sys.executable, "-IB", "-"], input=build.decoder(script), cwd=d, check=True)
                files = {str(f.relative_to(d)): f.read_text() for f in Path(d).rglob("*") if f.is_file()}
                self.assertEqual(files, self.sources)

    def test_size_limit_reported(self):
        with self.assertRaisesRegex(ValueError, "bytes, limit 1000"):
            list(build.build(self.raw, "0.2.0-rc27", FLEET, PROFILE, limit=1000))

    def test_private_toolchain(self):
        scripts = dict(build.build(self.raw, "v", FLEET, PROFILE, limit=1 << 20))
        self.assertNotIn(b"dl.google.com", scripts["anthropic"])
        codex = scripts["openai"]
        download = codex.index(b"https://dl.google.com/go/go1.26.6.linux-amd64.tar.gz")
        check = codex.index(b"  go.tar.gz' | sha256sum --check", download)
        unpack = codex.index(b"tar -xzf go.tar.gz", check)
        use = codex.index(b'PATH="$stage/go/bin:$PATH" GOTOOLCHAIN=local', unpack)
        self.assertLess(use, codex.index(b"go version |"))


class CompactTest(unittest.TestCase):
    def test_comments_and_literals(self):
        out = build.compact(SAMPLE)
        self.assertEqual(out.count("\n"), SAMPLE.count("\n"))
        self.assertIn("//go:build linux", out)
        self.assertNotIn("doc comment", out)
        self.assertNotIn("trailing", out)
        self.assertNotIn("block", out)
        self.assertNotIn("inline", out)
        self.assertIn('"// not a comment /* nor this */"', out)
        self.assertIn('"quote \\" // still string"', out)
        self.assertIn("`keep\n\t// this indentation and comment`", out)
        self.assertIn("\nfmt.Println(s, r, e, raw)\n", out)

    def test_compacted_sample_vets(self):
        if not go_available():
            self.skipTest("go not installed")
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "a"), Path(d, "b")
            for root, text in ((a, SAMPLE), (b, build.compact(SAMPLE))):
                root.mkdir()
                (root / "go.mod").write_text("module x\n\ngo 1.21\n")
                (root / "x.go").write_text(text)
            env = dict(os.environ, GOOS="linux", GOARCH="amd64", CGO_ENABLED="0", GOPROXY="off",
                       GOFLAGS="", GOWORK="off", GOCACHE=str(Path(d, "cache")))
            for root in (a, b):
                subprocess.run(["go", "vet", "."], cwd=root, env=env, check=True, capture_output=True)


class PinsTest(unittest.TestCase):
    def test_reject_bad_pins(self):
        for args in (("bad version", FLEET, PROFILE), ("v", "x", PROFILE), ("v", FLEET, "b" * 64)):
            with self.assertRaises(ValueError):
                list(build.build(b"{}", *args))

    def test_cli_requires_reviewed_sources(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o700)
            fake = Path(d, "fleet")
            fake.write_bytes(b"\x7fELF" + b"\0" * 14 + b"\x3e\x00")
            if not go_available():
                self.skipTest("go not installed")
            code = build.main([d, "--version", "v", "--fleet", str(fake), "--profile", PROFILE, "--source-sha", "0" * 64])
            self.assertEqual(code, 2)
            self.assertEqual(sorted(os.listdir(d)), ["fleet"])

    def test_elf_check(self):
        with tempfile.TemporaryDirectory() as d:
            arm = Path(d, "arm")
            arm.write_bytes(b"\x7fELF" + b"\0" * 14 + b"\xb7\x00")
            self.assertFalse(build.elf_amd64(arm))

    def test_with_t3_base_pin(self):
        with tempfile.TemporaryDirectory() as d:
            src, dest = Path(d, "a.sh"), Path(d, "b.sh")
            src.write_bytes(b"#!/bin/bash\n")
            with self.assertRaises(ValueError):
                with_t3.build(src, dest)
            with contextlib.redirect_stdout(io.StringIO()):
                with_t3.build(src, dest, hashlib.sha256(b"#!/bin/bash\n").hexdigest())
            self.assertTrue(dest.read_bytes().endswith(b"echo T3_INSTALLED_0.1.16\n"))


if __name__ == "__main__":
    unittest.main()

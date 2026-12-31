"""Fake engine programs and HTTP responses for tests.

The fakes are real executables, so the tests exercise ULTRON's subprocess
handling (streaming, cancellation, cleanup) without any model inference.
"""

import hashlib
import io
import os
import stat
import sys
import textwrap
from urllib import error as urlerror


def write_script(folder, name, body):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"#!{sys.executable}\n" + textwrap.dedent(body))
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


# sd-cli prints a "|====>   | 2/4 - 1.00s/it" bar; it writes the image to -o.
FAKE_SD = r'''
import base64, json, os, sys, time
args = sys.argv[1:]
mode = os.environ.get("FAKE_SD_MODE", "ok")
log = os.environ.get("FAKE_SD_LOG")
if log:
    with open(log, "a") as handle:
        handle.write(json.dumps(args) + "\n")
if mode == "fail":
    sys.stderr.write("[ERROR] stable-diffusion.cpp:123 - load model from 'x' failed\n")
    sys.exit(1)
if mode == "gpufail" and "--backend" not in args:
    sys.stderr.write("ggml_vulkan: Device lost: vk::Queue::submit: ErrorDeviceLost\n")
    sys.exit(1)
if mode == "oom":
    sys.stderr.write("ggml_new_object: not enough space in the context's memory pool\n")
    sys.exit(134)
steps = int(args[args.index("--steps") + 1]) if "--steps" in args else 20
out = args[args.index("-o") + 1]
sys.stdout.write("[INFO ] loading model\n"); sys.stdout.flush()
for step in range(1, steps + 1):
    sys.stdout.write(f"\r  |{'=' * step}>| {step}/{steps} - 1.00s/it")
    sys.stdout.flush()
    if mode == "slow":
        time.sleep(30)
sys.stdout.write("\n[I] sample completed in 1.00 s --- executor.cpp:22\n")
png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
if mode != "noimage":
    with open(out, "wb") as handle:
        handle.write(png)
sys.stdout.write(f"[INFO ] save result image 0 to '{out}'\n")
'''


class FakeResponse(io.BytesIO):
    """urlopen() stand-in that serves bytes, honouring a Range offset."""

    def __init__(self, data, status=200, chunk_hook=None):
        super().__init__(data)
        self.status = status
        self.chunk_hook = chunk_hook

    def getcode(self):
        return self.status

    def read(self, size=-1):
        block = super().read(size)
        if self.chunk_hook and block:
            self.chunk_hook(block)
        return block

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def fake_catalog_entry(data, label="Test", file="model.bin"):
    return {"label": label, "repo": "test/repo", "file": file, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "note": "Test model."}


def http_error(code):
    return urlerror.HTTPError("https://example.invalid", code, "error", {}, None)

"""Print the structure of a SWF: header, tags, ABC versions, compiler info.

usage: python3 swf_inspect.py A.swf [B.swf ...]
Compare a SWF that loads (e.g. HelpfulAdventurer.swf) against one that doesn't.
"""
import lzma
import struct
import sys
import zlib
from collections import Counter
from datetime import datetime, timezone

TAG_NAMES = {
    0: "End", 1: "ShowFrame", 9: "SetBackgroundColor", 41: "ProductInfo",
    43: "FrameLabel", 63: "DebugID", 64: "EnableDebugger2", 65: "ScriptLimits",
    69: "FileAttributes", 72: "DoABC(old)", 76: "SymbolClass", 77: "Metadata",
    82: "DoABC", 86: "DefineSceneAndFrameLabelData", 87: "DefineBinaryData",
    93: "EnableTelemetry",
}
PRODUCTS = {0: "unknown", 1: "Macromedia Flex for J2EE", 2: "Macromedia Flex for .NET",
            3: "Adobe Flex"}


def load(path):
    data = open(path, "rb").read()
    sig, version = data[:3], data[3]
    file_len = struct.unpack_from("<I", data, 4)[0]
    if sig == b"FWS":
        body = data[8:]
    elif sig == b"CWS":
        body = zlib.decompress(data[8:])
    elif sig == b"ZWS":
        props, stream = data[12:17], data[17:]
        body = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(
            props + struct.pack("<Q", file_len - 8) + stream, max_length=file_len - 8)
    else:
        raise ValueError(f"not a SWF: {sig!r}")
    return sig.decode(), version, file_len, body


def cstring(buf, pos):
    end = buf.index(b"\x00", pos)
    return buf[pos:end].decode("utf-8", "replace"), end + 1


def inspect(path):
    sig, version, file_len, body = load(path)
    nbits = body[0] >> 3
    rect_bytes = (5 + 4 * nbits + 7) // 8
    bits = int.from_bytes(body[:rect_bytes], "big")
    total = rect_bytes * 8
    vals = [(bits >> (total - 5 - nbits * (i + 1))) & ((1 << nbits) - 1) for i in range(4)]
    w, h = (vals[1] - vals[0]) // 20, (vals[3] - vals[2]) // 20
    pos = rect_bytes
    rate = body[pos + 1] + body[pos] / 256
    frames = struct.unpack_from("<H", body, pos + 2)[0]
    pos += 4

    print(f"== {path}")
    print(f"   {sig}, SWF {version}, {file_len:,} bytes, stage {w}x{h}, {rate:g} fps, {frames} frame(s)")

    counts = Counter()
    order = []
    while pos < len(body):
        code_len = struct.unpack_from("<H", body, pos)[0]
        code, length = code_len >> 6, code_len & 0x3F
        pos += 2
        if length == 0x3F:
            length = struct.unpack_from("<I", body, pos)[0]
            pos += 4
        tag = body[pos:pos + length]
        name = TAG_NAMES.get(code, f"tag{code}")
        counts[name] += 1
        if not order or order[-1] != name:
            order.append(name)

        try:
            describe_tag(code, name, tag, length, counts)
        except Exception as e:  # never let one odd tag stop the listing
            print(f"   {name}: couldn't decode ({e})")
        pos += length
        if code == 0:
            break

    if counts["DoABC"] > 5:
        print(f"   ... {counts['DoABC'] - 5} more DoABC tags")
    print("   tag order:", " > ".join(order[:25]) + (" ..." if len(order) > 25 else ""))
    print("   tag counts:", dict(counts.most_common()))
    print()


def describe_tag(code, name, tag, length, counts):
        if code == 69:
            f = tag[0]
            flags = [n for b, n in [(0x40, "DirectBlit"), (0x20, "GPU"), (0x10, "HasMetadata"),
                                    (0x08, "AS3"), (0x01, "UseNetwork")] if f & b]
            print(f"   FileAttributes: 0x{f:02x} {flags}")
        elif code == 41:
            pid, edition, major, minor = struct.unpack_from("<IIBB", tag, 0)
            build = struct.unpack_from("<Q", tag, 10)[0]
            date = struct.unpack_from("<Q", tag, 18)[0]
            when = datetime.fromtimestamp(date / 1000, timezone.utc).date()
            print(f"   ProductInfo: {PRODUCTS.get(pid, pid)} {major}.{minor} build {build}, compiled {when}")
        elif code == 82:
            flags = struct.unpack_from("<I", tag, 0)[0]
            abc_name, p = cstring(tag, 4)
            minor, major = struct.unpack_from("<HH", tag, p)
            if counts[name] <= 5:
                print(f"   DoABC #{counts[name]}: name={abc_name!r} flags={flags} "
                      f"ABC {major}.{minor} size={length:,}")
        elif code == 72:
            minor, major = struct.unpack_from("<HH", tag, 0)
            print(f"   DoABC(old): ABC {major}.{minor} size={length:,}")
        elif code == 76:
            n = struct.unpack_from("<H", tag, 0)[0]
            p, syms = 2, []
            for _ in range(n):
                tid = struct.unpack_from("<H", tag, p)[0]
                s, p = cstring(tag, p + 2)
                syms.append((tid, s))
            root = [s for tid, s in syms if tid == 0]
            print(f"   SymbolClass: {n} symbol(s), document class = {root}")
        elif code == 65:
            rec, timeout = struct.unpack_from("<HH", tag, 0)
            print(f"   ScriptLimits: recursion={rec} timeout={timeout}s")
        elif code == 77:
            print(f"   Metadata: {tag[:120].decode('utf-8', 'replace')}...")
        elif code == 93:
            print("   EnableTelemetry present")


for p in sys.argv[1:]:
    inspect(p)

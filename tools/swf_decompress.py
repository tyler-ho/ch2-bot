"""Convert a compressed SWF (LZMA "ZWS" or zlib "CWS") into an uncompressed one (FWS).

usage: python3 tools/swf_decompress.py BridgeMod.swf
"""
import lzma
import struct
import sys
import zlib

path = sys.argv[1]
data = open(path, "rb").read()
sig, version = data[:3], data[3]

if sig == b"FWS":
    print(f"{path} is already uncompressed (FWS, SWF {version})")
    sys.exit(0)
if sig == b"CWS":
    # CWS layout: "CWS" | version | uncompressed file length (u32 LE) | zlib stream
    file_len = struct.unpack_from("<I", data, 4)[0]
    out = b"FWS" + data[3:8] + zlib.decompress(data[8:])
    if len(out) != file_len:
        sys.exit(f"decompressed to {len(out)} bytes, header says {file_len}")
    open(path, "wb").write(out)
    sys.exit(print(f"{path}: CWS -> FWS, SWF {version}, {len(out)} bytes"))
if sig != b"ZWS":
    sys.exit(f"{path}: not a compressed SWF (signature {sig!r})")

# ZWS layout: "ZWS" | version | uncompressed file length (u32 LE, includes the
# 8-byte header) | compressed length (u32 LE) | 5 LZMA props | LZMA stream
file_len = struct.unpack_from("<I", data, 4)[0]
props = data[12:17]
stream = data[17:]

# Rebuild a classic .lzma header (props + u64 uncompressed size) so Python can decode it.
body_len = file_len - 8
body = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(
    props + struct.pack("<Q", body_len) + stream, max_length=body_len
)
if len(body) != body_len:
    sys.exit(f"decompressed {len(body)} bytes, expected {body_len}")

out = b"FWS" + bytes([version]) + struct.pack("<I", file_len) + body
open(path, "wb").write(out)
print(f"{path}: ZWS -> FWS, SWF {version}, {len(out)} bytes")

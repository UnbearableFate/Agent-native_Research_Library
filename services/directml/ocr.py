"""Windows helper. One length-prefixed BGR raster per request, one JSON line per reply."""

import json
import struct
import sys


def adapters():
    """Enumerate DXGI adapters in the device_id order used by DirectML."""
    import ctypes as ct
    import uuid

    class Desc(ct.Structure):
        _fields_ = [
            ("name", ct.c_wchar * 128),
            ("vendor", ct.c_uint32),
            ("ids", ct.c_uint32 * 3),
            ("vram", ct.c_size_t),
            ("system", ct.c_size_t),
            ("shared", ct.c_size_t),
            ("luid", ct.c_uint32 * 2),
            ("flags", ct.c_uint32),
        ]

    def method(obj, slot, *args):
        table = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
        return ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, *args)(table[slot])

    factory = ct.c_void_p()
    iid = uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le
    ct.OleDLL("dxgi").CreateDXGIFactory1(iid, ct.byref(factory))
    result = []
    try:
        enum = method(factory, 12, ct.c_uint, ct.POINTER(ct.c_void_p))
        device = ct.c_void_p()
        index = 0
        while enum(factory, index, ct.byref(device)) == 0:
            try:
                info = Desc()
                if method(device, 10, ct.POINTER(Desc))(device, ct.byref(info)) != 0:
                    raise RuntimeError("DXGI GetDesc1 failed")
                if not info.flags & 2:
                    result.append(
                        dict(id=index, name=info.name, vendor=info.vendor, vram=info.vram)
                    )
            finally:
                method(device, 2)(device)
            index += 1
    finally:
        method(factory, 2)(factory)
    return result


def select(devices, request="auto"):
    choices = [
        d for d in devices if d["vendor"] in (0x1002, 0x10DE) and request in ("auto", str(d["id"]))
    ]
    if not choices:
        raise RuntimeError(f"No AMD/NVIDIA DirectML adapter matching {request}")
    return max(choices, key=lambda d: d["vram"])


def main():
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    probe = "--probe" in sys.argv
    devices = adapters()
    device = select(devices, next((a for a in sys.argv[1:] if a != "--probe"), "auto"))
    engine = RapidOCR()
    sessions = (engine.text_det.infer, engine.text_cls.infer, engine.text_rec.session)
    for model in sessions:
        model.session.set_providers([("DmlExecutionProvider", {"device_id": device["id"]})])
        if model.session.get_providers()[0] != "DmlExecutionProvider":
            raise RuntimeError("DirectML unavailable")
        model.session.disable_fallback()
    if probe:
        print(
            json.dumps(
                {"available": devices, "selected": device, "provider": "DmlExecutionProvider"}
            )
        )
        return
    stream = sys.stdin.buffer
    while header := stream.read(8):
        width, height = struct.unpack("<II", header)
        if not (0 < width <= 2400 and 0 < height <= 2400):
            raise ValueError("invalid raster")
        pixels = stream.read(width * height * 3)
        image = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3)
        lines, _ = engine(image)
        print(json.dumps([line[1] for line in lines or []]), flush=True)


if __name__ == "__main__":
    main()

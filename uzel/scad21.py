"""Isolated Windows reader for the x64 SCAD Office 21.1.9.7 SDK.

The parent creates a private copy named model.spr. The child loads the vendor
DLL from the installed program only. It has no project write calls.
"""
import ctypes as c
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


class Activation(c.Structure):
    _fields_ = [
        ("size", c.c_uint), ("flags", c.c_uint), ("source", c.c_wchar_p),
        ("architecture", c.c_ushort), ("language", c.c_ushort),
        ("directory", c.c_wchar_p), ("resource", c.c_void_p),
        ("application", c.c_wchar_p), ("module", c.c_void_p),
    ]


class Node(c.Structure):
    _pack_ = 1
    _fields_ = [("text", c.c_void_p), ("x", c.c_double), ("y", c.c_double),
                ("z", c.c_double), ("flag", c.c_ubyte)]


def check_version(dll):
    version = c.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(dll, None)
    if not size:
        raise ValueError("SCADAPIX.dll not found")
    buf = c.create_string_buffer(size)
    info, length = c.POINTER(c.c_uint)(), c.c_uint()
    if not version.GetFileVersionInfoW(dll, 0, size, buf) or not version.VerQueryValueW(
        buf, "\\", c.byref(info), c.byref(length)
    ):
        raise ValueError("Missing version info")
    if length.value < 16 or info[2] != (21 << 16 | 1) or info[3] != (9 << 16 | 7):
        raise ValueError("Expected SCAD API 21.1.9.7")


def extract():
    root = Path(r"C:\SCAD Soft\SCAD Office\64")
    dll = str(root / "SCADAPIX.dll")
    check_version(dll)
    # Use the vendor application manifest to resolve VC90 CRT and MFC assemblies.
    # This activation lives only in the short-lived reader process.
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateActCtxW.restype = c.c_void_p
    params = Activation(c.sizeof(Activation), 8, str(root / "SCADX.exe"), 0, 0, None, 1)
    ctx = kernel.CreateActCtxW(c.byref(params))
    cookie = c.c_size_t()
    if ctx == c.c_void_p(-1).value or not kernel.ActivateActCtx(c.c_void_p(ctx), c.byref(cookie)):
        raise c.WinError(c.get_last_error())
    with os.add_dll_directory(root):
        api = c.WinDLL(dll)
        return collect(api, str(Path("model.spr").resolve()).encode("mbcs", "strict"))


def collect(api, filename):
    # Signatures from API/Include/{SCADAPIX,ScadApiSchema,ScadStructHelpAPI}.hxx.
    handle, num, code = c.c_void_p, c.c_uint, c.c_ushort
    ref = c.POINTER(num)
    signatures = {
        "ApiCreate": (code, c.POINTER(handle)), "ApiRelease": (code, c.POINTER(handle)),
        "ApiReadProject": (code, handle, c.c_char_p),
        "ApiGetQuantityNode": (num, handle), "ApiGetElemQuantity": (num, handle),
        "ApiGetQuantityLoad": (num, handle), "ApiIsNodeDeleted": (num, handle, num),
        "ApiIsElemDeleted": (num, handle, num), "ApiGetNode": (c.POINTER(Node), handle, num),
        "ApiGetBound": (num, handle, num),
        "ApiElemGetData": (code, handle, num, ref, ref, ref, c.POINTER(ref)),
    }
    for name, (returns, *args) in signatures.items():
        fn = getattr(api, name)
        fn.restype, fn.argtypes = returns, args

    def check(status):
        if status:
            raise ValueError(f"SCAD API code {status}")

    obj = handle()
    check(api.ApiCreate(c.byref(obj)))
    try:
        check(api.ApiReadProject(obj, filename))
        nn, ne = api.ApiGetQuantityNode(obj), api.ApiGetElemQuantity(obj)
        if max(nn, ne) > 100_000:
            raise ValueError("Too many objects")
        nodes, elements = [], []
        for i in range(1, nn + 1):
            if api.ApiIsNodeDeleted(obj, i):
                continue
            n = api.ApiGetNode(obj, i).contents
            nodes.append({"id": i, "xyz": [n.x, n.y, n.z], "bound": api.ApiGetBound(obj, i)})
        for i in range(1, ne + 1):
            if api.ApiIsElemDeleted(obj, i):
                continue
            typ, rigidity, count, ids = num(), num(), num(), ref()
            check(api.ApiElemGetData(obj, i, c.byref(typ), c.byref(rigidity),
                                     c.byref(count), c.byref(ids)))
            if not ids or not 1 <= count.value <= 128:
                raise ValueError("Invalid element")
            elements.append({"id": i, "type": typ.value, "rigidity": rigidity.value, "nodes": ids[:count.value]})
        return {"source": "SCAD++", "units": "m", "nodes": nodes, "elements": elements,
                "load_cases": api.ApiGetQuantityLoad(obj)}
    finally:
        api.ApiRelease(c.byref(obj))


def read_spr(path):
    if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
        raise ValueError("Для SPR нужны Windows, Python x64 и SCAD Office 21.1.9.7.")
    try:
        with tempfile.TemporaryDirectory(prefix="uzel-") as work:
            shutil.copyfile(path, Path(work) / "model.spr")
            result = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve())],
                                    cwd=work, capture_output=True, timeout=40,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("SCAD API не ответил за 40 с. Используйте кнопку «Узел» в SCAD++.") from exc
    if result.returncode:
        reason = result.stderr.decode("ascii", "ignore").strip()[-100:]
        raise ValueError(f"Не удалось прочитать SPR через SCAD Office 21.1.9.7. {reason}")
    return result.stdout


if __name__ == "__main__":
    try:
        print(json.dumps(extract(), allow_nan=False, separators=(",", ":")))
    except (OSError, ValueError, AttributeError) as error:
        print(ascii(str(error)), file=sys.stderr)
        sys.exit(1)

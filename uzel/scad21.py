"""Read-only, isolated adapter for the documented SCAD Office 21.1.9.7 x64 ABI.

Normal reads always use a private copy. Only a separate, local diagnostic command
can explicitly request a second read of the original path for comparison.
"""
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uzel.mesh import MAX_PER_ELEMENT, Mesh, check_counts
from uzel.diagnostics import diagnose_result, diagnostic

VERSION = "21.1.9.7"
SIGNATURE = b"*Schema*"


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
        raise ValueError(f"{Path(dll).name} not found or invalid")
    buf = c.create_string_buffer(size)
    info, length = c.POINTER(c.c_uint)(), c.c_uint()
    if not version.GetFileVersionInfoW(dll, 0, size, buf) or not version.VerQueryValueW(
        buf, "\\", c.byref(info), c.byref(length)
    ):
        raise ValueError("Missing version info")
    if length.value < 16:
        raise ValueError("Missing version data")
    actual = f"{info[2] >> 16}.{info[2] & 65535}.{info[3] >> 16}.{info[3] & 65535}"
    if actual != VERSION:
        raise ValueError(f"SCAD_UNSUPPORTED_API. {Path(dll).name} {actual}, expected {VERSION}")
    return actual


def extract(filename=b"model.spr", *, probe=False, inventory=False):
    root = Path(os.environ.get("UZEL_SCAD_BIN", r"C:\SCAD Soft\SCAD Office\64")).resolve()
    dll = str(root / "SCADAPIX.dll")
    dll_version = check_version(dll)
    exe_version = check_version(str(root / "SCADX.exe"))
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
        data = collect(c.WinDLL(dll), filename, probe=probe, inventory=inventory)
        meta = data if probe else data.meta
        meta.update(api_version=dll_version, executable_version=exe_version)
        return data


def collect(api, filename, *, probe=False, inventory=False):
    # Signatures from API/Include/{SCADAPIX,ScadApiSchema,ScadStructHelpAPI}.hxx.
    handle, num, code = c.c_void_p, c.c_uint, c.c_ushort
    ref = c.POINTER(num)
    signatures = {
        "ApiCreate": (code, c.POINTER(handle)), "ApiRelease": (code, c.POINTER(handle)),
        "ApiReadProject": (code, handle, c.c_char_p),
        "ApiGetQuantityNode": (num, handle), "ApiGetElemQuantity": (num, handle),
        "ApiGetQuantityLoad": (num, handle), "ApiIsNodeDeleted": (num, handle, num),
        "ApiIsElemDeleted": (num, handle, num), "ApiGetNode": (c.POINTER(Node), handle, num),
        "ApiGetBound": (num, handle, num), "ApiGetQuantityRigid": (num, handle),
        "ApiGetTypeSchema": (num, handle), "ApiGetTypeSystem": (num, handle),
        "ApiGetQuantityPhrase": (num, handle), "ApiGetLastError": (code, handle),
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
        status = api.ApiReadProject(obj, filename)
        last_error = api.ApiGetLastError(obj)
        if status or last_error:
            raise ValueError(f"ApiReadProject={status}, ApiGetLastError={last_error}")
        nn, ne = api.ApiGetQuantityNode(obj), api.ApiGetElemQuantity(obj)
        check_counts(nn, ne)
        schema = api.ApiGetTypeSchema(obj)
        result = Mesh("ФОРУМ" if schema == 2 else "SCAD++", raw_nodes=nn, raw_elements=ne,
                      load_cases=api.ApiGetQuantityLoad(obj), rigidities=api.ApiGetQuantityRigid(obj),
                      schema=schema, system=api.ApiGetTypeSystem(obj), messages=api.ApiGetQuantityPhrase(obj),
                      adapter=f"SCAD API {VERSION}", api_version=VERSION, read_code=status, last_error=last_error)
        if probe:
            result.meta["active_nodes"] = sum(not api.ApiIsNodeDeleted(obj, i) for i in range(1, nn + 1))
            result.meta["active_elements"] = sum(not api.ApiIsElemDeleted(obj, i) for i in range(1, ne + 1))
            return result.meta
        for i in range(1, nn + 1):
            if api.ApiIsNodeDeleted(obj, i):
                continue
            n = api.ApiGetNode(obj, i).contents
            result.add_node(i, n.x, n.y, n.z, api.ApiGetBound(obj, i))
        typ, rigidity, count, ids = num(), num(), num(), ref()
        buffers = (c.byref(typ), c.byref(rigidity), c.byref(count), c.byref(ids))
        for i in range(1, ne + 1):
            if api.ApiIsElemDeleted(obj, i):
                continue
            check(api.ApiElemGetData(obj, i, *buffers))
            if not ids or not 1 <= count.value <= MAX_PER_ELEMENT:
                raise ValueError(f"Invalid node count, element {i}")
            result.add_element(i, typ.value, rigidity.value, ids[:count.value])
        if inventory:
            from uzel.scad_inventory import collect_tables
            result.tables = collect_tables(api, obj)
            if api.ApiGetLastError(obj) or api.ApiGetQuantityPhrase(obj):
                raise ValueError("SCAD API reported an issue during the table audit")
        return result
    finally:
        api.ApiRelease(c.byref(obj))


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _run(work, suffix, *, probe=False, original=None, inventory=False):
    if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
        raise ValueError("Для SPR и OPR нужны Windows, Python x64 и SCAD Office 21.1.9.7.")
    args = [sys.executable, "-I", str(Path(__file__).resolve()), suffix]
    if inventory:
        args.append("--inventory")
    if probe:
        args.append("--probe")
        if original is not None:
            args.append(str(original.resolve()))
    try:
        result = subprocess.run(args, cwd=work, capture_output=True, timeout=180,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("SCAD_API_TIMEOUT. SCAD API не ответил за 180 с. Используйте кнопку «Узел» в SCAD++.") from exc
    if result.returncode:
        reason = result.stderr.decode("ascii", "ignore").strip()[-150:]
        raise ValueError("SCAD_READ_ERROR. Проверьте проект в SCAD++, версию 21.1.9.7 и UZEL_SCAD_BIN. "
                         f"Можно открыть снимок через кнопку «Узел». {reason or result.returncode}")
    if probe:
        try:
            return json.loads(result.stdout)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("SCAD_READ_ERROR. Ответ процесса диагностики повреждён.") from exc


def _copy(path, work):
    suffix = path.suffix.lower()
    if suffix not in (".spr", ".opr"):
        raise ValueError("Ожидался файл SPR или OPR.")
    copy = work / ("model" + suffix)
    shutil.copyfile(path, copy)
    with copy.open("rb") as f:
        if f.read(len(SIGNATURE)) != SIGNATURE:
            raise ValueError("SCAD_UNSUPPORTED_HEADER. Не найден бинарный заголовок *Schema*. "
                             "Проверьте тип проекта или откройте его в SCAD++ и используйте «Узел».")
    digest = sha256(copy)
    if sha256(path) != digest:
        raise ValueError("SCAD_FILE_CHANGED. Файл изменился во время чтения. Повторите открытие.")
    return suffix, digest


def read_spr(path, *, inventory=False):
    with tempfile.TemporaryDirectory(prefix="uzel-") as directory:
        work = Path(directory)
        suffix, digest = _copy(path, work)
        if inventory:
            _run(work, suffix, inventory=True)
        else:
            _run(work, suffix)
        mesh = Mesh.load_ipc(work / "data.bin")
        if inventory:
            mesh.tables = json.loads((work / "tables.json").read_bytes())
            if sha256(path) != digest or sha256(work / ("model" + suffix)) != digest:
                raise ValueError("SCAD_FILE_CHANGED. Проект изменился во время сравнения.")
        mesh.digest = digest
        mesh.meta["file_bytes"] = (work / ("model" + suffix)).stat().st_size
        mesh.meta["diagnostic"] = diagnostic(mesh.meta, len(mesh.nid), len(mesh.eid))
        return mesh


def diagnose(path, *, probe_original=False):
    """Report only technical metadata on stdout. No paths or SCAD message text."""
    with tempfile.TemporaryDirectory(prefix="uzel-") as directory:
        work = Path(directory)
        suffix, digest = _copy(path, work)
        copy = work / ("model" + suffix)
        counts = _run(work, suffix, probe=True)
        report = {"signature": SIGNATURE.decode("ascii"), "file_bytes": copy.stat().st_size,
                  "sha256": digest, "api_version": counts["api_version"],
                  "executable_version": counts.get("executable_version"), "copy": counts}
        if probe_original:
            report["original"] = _run(work, suffix, probe=True, original=path)
            report["same_read"] = report["original"] == report["copy"]
        report["unchanged"] = sha256(copy) == digest == sha256(path)
        if not report["unchanged"]:
            raise ValueError("SCAD_FILE_CHANGED. Контрольные суммы отличаются. Повторите диагностику.")
        report["diagnostic"] = diagnose_result(report)
        report["status"] = "unavailable" if report["diagnostic"] else "readable"
        return report


if __name__ == "__main__":
    try:
        if len(sys.argv) not in (2, 3, 4) or sys.argv[1] not in (".spr", ".opr"):
            raise ValueError("Expected project type")
        inventory = sys.argv[2:] == ["--inventory"]
        probe = len(sys.argv) > 2 and sys.argv[2] == "--probe"
        if len(sys.argv) > 2 and not (probe or inventory):
            raise ValueError("Expected --probe or --inventory")
        name = ("model" + sys.argv[1]).encode("ascii")
        if len(sys.argv) == 4:
            name = sys.argv[3].encode("mbcs", "strict")
            if name.decode("mbcs") != sys.argv[3]:
                raise ValueError("Original path cannot be represented in the Windows code page")
        result = extract(name, probe=probe, inventory=inventory)
        if probe:
            print(json.dumps(result, ensure_ascii=True))
        else:
            result.save_ipc(Path("data.bin"))
            if inventory:
                with Path("tables.json").open("x", encoding="utf-8") as file:
                    json.dump(result.tables, file, allow_nan=False, separators=(",", ":"))
    except (OSError, ValueError, AttributeError, OverflowError) as error:
        print(ascii(str(error)), file=sys.stderr)
        sys.exit(1)

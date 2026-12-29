// Windows JScript for SCAD++ PreProcessor. Only the read-only Model and View are used.
function uzelCheck(error) {
    if (error) throw new Error(String(error));
}

function uzelArray(value) {
    if (value == null) return [];
    return (value instanceof Array) ? value : value.toArray();
}

function uzelNumber(n) {
    if (typeof n != "number" || !isFinite(n)) throw new Error("Invalid value from SCAD++");
    return String(n);
}

function uzelIds(values) {
    var a = uzelArray(values), out = [];
    for (var k = 0; k < a.length; k++) out.push(uzelNumber(a[k]));
    return "[" + out.join(",") + "]";
}

function uzelWrite(engine, file) {
    var model = engine.GetModel();
    var selection = {ListNode:null, ListElem:null};
    engine.GetView().GetSelection(selection);
    var nn = model.GetQuantityNode(), ne = model.GetQuantityElem();
    if (nn > 100000 || ne > 100000) throw new Error("Limit: 100000 nodes / elements");
    var i, n, e, comma = "";
    file.Write('{"units":"m","source":"SCAD++","selection":{"nodes":' +
        uzelIds(selection.ListNode) + ',"elements":' + uzelIds(selection.ListElem) +
        '},"load_cases":' + uzelNumber(model.GetQuantityLoading()) + ',"nodes":[');
    for (i = 1; i <= nn; i++) {
        n = {Text:"", x:0, y:0, z:0, Flag:0};
        uzelCheck(model.GetNode(i, n));
        if (n.Flag & 128) continue;
        file.Write(comma + '{"id":' + i + ',"xyz":' + uzelIds([n.x,n.y,n.z]) +
            ',"bound":' + uzelNumber(model.GetBound(i)) + '}');
        comma = ",";
    }
    file.Write('],"elements":[');
    comma = "";
    for (i = 1; i <= ne; i++) {
        e = {Text:"", TypeElem:0, Flag:0, TypeRigid:0, QuantityNode:0, ListNode:null};
        uzelCheck(model.GetElem(i, e));
        if (e.Flag & 128) continue;
        var list = uzelArray(e.ListNode);
        if (list.length != e.QuantityNode) throw new Error("Bad node count in FE " + i);
        file.Write(comma + '{"id":' + i + ',"type":' + uzelNumber(e.TypeElem) +
            ',"rigidity":' + uzelNumber(e.TypeRigid) + ',"nodes":' + uzelIds(list) + '}');
        comma = ",";
    }
    file.Write("]}");
}

function Plugin_Execute(engine) {
    try {
        var shell = new ActiveXObject("WScript.Shell");
        var fs = new ActiveXObject("Scripting.FileSystemObject");
        var dir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\\UzelFEM");
        var config = dir + "\\launcher.txt";
        if (!fs.FileExists(config)) throw new Error("Run install_scad.py for this user.");
        var launcher = fs.OpenTextFile(config, 1, false, -1);
        var python = launcher.ReadLine(), script = launcher.ReadLine();
        launcher.Close();
        if (!fs.FileExists(python) || !fs.FileExists(script))
            throw new Error("Python or Uzel was moved. Run install_scad.py again.");
        var tmp = fs.BuildPath(dir, fs.GetTempName());
        var stream = fs.CreateTextFile(tmp, false, false);
        try {
            uzelWrite(engine, stream);
        } catch (problem) {
            stream.Close();
            fs.DeleteFile(tmp);
            throw problem;
        }
        stream.Close();
        shell.Run('"' + python + '" -I "' + script + '" panel --incoming "' + tmp + '"', 0, false);
    } catch (problem) {
        engine.Cancel("Uzel: " + (problem.message || String(problem)));
    }
}

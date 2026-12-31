// SCAD++ PreProcessor, Windows JScript 5.x. Read only through Model and View.
function uzelCheck(error) {
    if (error) throw new Error(String(error));
}

function uzelNow() {
    return new Date().getTime();
}

function uzelArray(value) {
    if (value == null) return [];
    return (value instanceof Array) ? value : value.toArray();
}

function uzelNumber(n) {
    if (typeof n != "number" || !isFinite(n)) throw new Error("Invalid number from SCAD++");
    return String(n);
}

function uzelIds(values) {
    var a = uzelArray(values), out = [];
    for (var k = 0; k < a.length; k++) out.push(uzelNumber(a[k]));
    return "[" + out.join(",") + "]";
}

// Keep the entire wire format ASCII, including non-Latin captions from COM.
function uzelQuoted(value) {
    return '"' + String(value || "").replace(/["\\\x00-\x1f\u007f-\uffff]/g, function(ch) {
        return "\\u" + ("000" + ch.charCodeAt(0).toString(16)).slice(-4);
    }) + '"';
}

function uzelGroups(model) {
    // SCAD_Plugins.pdf, Model.GetGroupElem. General groups are optional in older hosts.
    // Build this section separately. A failed COM read must never look like an empty group.
    var count = model.GetQuantityGroupElem(), total = 0, rows = [];
    if (count < 0 || count > 100000) throw new Error("Too many groups");
    for (var i = 1; i <= count; i++) {
        var group = {Text:"", QuantityElem:0, ListElem:null};
        uzelCheck(model.GetGroupElem(i, group));
        var ids = uzelArray(group.ListElem), ranges = [], low, high;
        total += ids.length;
        if (group.QuantityElem != ids.length || total > 12000000 || String(group.Text || "").length > 4096)
            throw new Error("Invalid group");
        for (var j = 0; j < ids.length; j++) {
            var n = ids[j];
            if (n <= 0 || n > 3000000 || n !== Math.floor(n)) throw new Error("Invalid FE in group");
            if (j === 0) low = high = n;
            else if (n === high + 1) high = n;
            else {
                ranges.push("[" + low + "," + high + "]");
                low = high = n;
            }
        }
        if (ids.length) ranges.push("[" + low + "," + high + "]");
        var row = '{"id":' + i + ',"name":' + uzelQuoted(group.Text) + ',"count":' + ids.length +
            ',"runs":[' + ranges.join(",") + ']}';
        if (row.length > 3900000) throw new Error("Oversized group");
        rows.push(row);
    }
    if (model.GetQuantityGroupElem() !== count) throw new Error("Group table changed");
    return rows;
}

function uzelWrite(engine, file, started) {
    started = started || uzelNow();
    var model = engine.GetModel();
    var selection = {ListNode:null, ListElem:null};
    engine.GetView().GetSelection(selection);
    var nn = model.GetQuantityNode(), ne = model.GetQuantityElem(), loads = model.GetQuantityLoading();
    if (nn > 3000000 || ne > 3000000) throw new Error("Limit: 3000000 nodes / elements");
    var buffer = [], progress = true;
    function flush(done) {
        if (buffer.length) file.Write(buffer.join(""));
        buffer = [];
        if (progress && nn + ne) {
            try { engine.SetProgress(done, nn + ne); }
            catch (unsupported) { progress = false; }
        }
    }
    var i, n, e, nodeCount = 0, elemCount = 0;
    file.Write('{"format":"uzel.scad.v2","units":"m","source":"SCAD++","selection":{"nodes":' +
        uzelIds(selection.ListNode) + ',"elements":' + uzelIds(selection.ListElem) +
        '},"raw_nodes":' + uzelNumber(nn) + ',"raw_elements":' + uzelNumber(ne) +
        ',"load_cases":' + uzelNumber(loads) + ',"nodes":[');
    var nodesStarted = uzelNow();
    for (i = 1; i <= nn; i++) {
        n = {Text:"", x:0, y:0, z:0, Flag:0};
        uzelCheck(model.GetNode(i, n));
        if (n.Flag & 128) continue;
        buffer.push((nodeCount ? "," : "") + '{"id":' + i + ',"xyz":[' +
            uzelNumber(n.x) + ',' + uzelNumber(n.y) + ',' + uzelNumber(n.z) +
            '],"bound":' + uzelNumber(model.GetBound(i)) + '}');
        nodeCount++;
        if (buffer.length >= 1024) flush(i);
    }
    flush(nn);
    file.Write('],"elements":[');
    var elemsStarted = uzelNow();
    for (i = 1; i <= ne; i++) {
        e = {Text:"", TypeElem:0, Flag:0, TypeRigid:0, NumInsert:0, NumSysCoord:0,
             NumSysCoordEffors:0, NumBed:0, NumStress:0, QuantityNode:0, ListNode:null};
        uzelCheck(model.GetElem(i, e));
        if (e.Flag & 128) continue;
        var list = uzelArray(e.ListNode);
        if (list.length != e.QuantityNode) throw new Error("Bad node count in FE " + i);
        buffer.push((elemCount ? "," : "") + '{"id":' + i + ',"type":' + uzelNumber(e.TypeElem) +
            ',"rigidity":' + uzelNumber(e.TypeRigid) + ',"nodes":' + uzelIds(list) + '}');
        elemCount++;
        if (buffer.length >= 1024) flush(nn + i);
    }
    flush(nn + ne);
    var groupsStarted = uzelNow(), groups = null;
    try { groups = uzelGroups(model); } catch (unavailable) {}
    if (model.GetQuantityNode() != nn || model.GetQuantityElem() != ne || model.GetQuantityLoading() != loads)
        throw new Error("Model changed during export. Try again.");
    if (groups !== null) file.Write('],"groups":[' + groups.join(","));
    file.Write('],"completed":{"nodes":' + nodeCount + ',"elements":' + elemCount +
        ',"started_ms":' + started + ',"nodes_ms":' + (elemsStarted - nodesStarted) +
        ',"elements_ms":' + (groupsStarted - elemsStarted) + ',"groups_ms":' + (uzelNow() - groupsStarted) +
        ',"groups":' + (groups === null ? "null" : groups.length) + '}}');
}

function Plugin_Execute(engine) {
    var started = uzelNow(), stream = null, tmp = null, fs = null, dir = null;
    var phase = "launcher";
    try {
        var shell = new ActiveXObject("WScript.Shell");
        fs = new ActiveXObject("Scripting.FileSystemObject");
        dir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\\UzelFEM");
        var config = dir + "\\launcher.txt";
        if (!fs.FileExists(config)) throw new Error("Run install_scad.py for this user.");
        var launcher = fs.OpenTextFile(config, 1, false, -1);
        var python = launcher.ReadLine(), script = launcher.ReadLine();
        launcher.Close();
        if (!fs.FileExists(python) || !fs.FileExists(script))
            throw new Error("Python or Uzel was moved. Run install_scad.py again.");
        if (fs.FileExists(dir + "\\bridge-test.once")) {
            dir = dir + "\\bridge-test";
            if (!fs.FolderExists(dir)) fs.CreateFolder(dir);
        }
        phase = "export";
        tmp = fs.BuildPath(dir, fs.GetTempName());
        stream = fs.CreateTextFile(tmp, false, false);
        uzelWrite(engine, stream, started);
        stream.Close();
        stream = null;
        phase = "handoff";
        var closed = uzelNow();
        shell.Run('"' + python + '" -I "' + script + '" panel --incoming "' + tmp +
            '" --closed-ms ' + closed, 0, false);
    } catch (problem) {
        try {
            if (stream) stream.Close();
            if (tmp && fs.FileExists(tmp)) fs.DeleteFile(tmp);
            if (dir && fs.FolderExists(dir)) {
                var log = fs.CreateTextFile(dir + "\\last-js-error.txt", true, false);
                log.Write(phase + " " + started + " " + (problem.number || 0));
                log.Close();
            }
        } catch (ignored) {}
        engine.Cancel("Uzel (" + phase + "): " + (problem.message || String(problem)));
    }
}

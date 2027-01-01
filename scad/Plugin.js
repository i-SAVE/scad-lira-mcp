// SCAD++ PreProcessor, Windows JScript 5.x. Ordinary launches export read-only snapshots.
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

function uzelWrite(engine, file, started, auditLoads) {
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
    // An isolated test export can independently attest the saved load/mass rows on reopen.
    // Preserve the exact ASCII representation so its digest also covers signed coefficients.
    var audit = "";
    if (auditLoads && loads <= 1024) {
        try {
            var raw = uzelMassData(model);
            if (raw.length <= 500000) audit = ',"loading":' + uzelQuoted(raw);
        } catch (unavailableLoads) {}
    }
    if (groups !== null) file.Write('],"groups":[' + groups.join(","));
    file.Write('],"completed":{"nodes":' + nodeCount + ',"elements":' + elemCount +
        ',"started_ms":' + started + ',"nodes_ms":' + (elemsStarted - nodesStarted) +
        ',"elements_ms":' + (groupsStarted - elemsStarted) + ',"groups_ms":' + (uzelNow() - groupsStarted) +
        ',"groups":' + (groups === null ? "null" : groups.length) + audit + '}}');
}

// SCAD_Plugins.pdf pp. 6, 9, 13-15 and 27. The editor exists only in Plugin_Execute.
// This channel is enabled solely in a separately launched copy. No URLs, filenames,
// script text or element lists are accepted from a model or the browser.
function uzelExchange(session, op) {
    var req = new ActiveXObject("WinHttp.WinHttpRequest.5.1");
    req.Open("POST", "http://127.0.0.1:" + session.port + "/editor/" + op, false);
    req.SetProxy(1);
    req.Option(6) = false;
    req.SetTimeouts(3000, 3000, 10000, 175000);
    req.SetRequestHeader("X-Uzel-Editor", session.secret);
    req.Send();
    if (req.Status != 200) throw new Error("Editor session rejected");
    return String(req.ResponseText);
}

function uzelSession(shell, fs, base) {
    var env = shell.Environment("PROCESS");
    var id = String(env("UZEL_EDIT_SESSION")), port = String(env("UZEL_EDIT_PORT"));
    var secret = String(env("UZEL_EDIT_SECRET")), proof = String(env("UZEL_EDIT_PROOF"));
    if (!/^[a-f0-9]{32}$/.test(id) || !/^[1-9][0-9]{0,4}$/.test(port) || Number(port) > 65535 ||
        !/^[a-f0-9]{64}$/.test(secret) || !/^[a-f0-9]{64}$/.test(proof)) return null;
    var dir = base + "\\edits\\" + id + "\\";
    if (!fs.FileExists(dir + "armed")) return null;
    fs.MoveFile(dir + "armed", dir + "claimed");
    return {port:port, secret:secret, proof:proof, dir:dir};
}

function uzelList(text, max) {
    if (!/^[0-9,]+$/.test(text)) throw new Error("Invalid member list");
    var ids = text.split(","), seen = {};
    if (!ids.length || ids.length > max) throw new Error("Invalid member count");
    for (var k = 0; k < ids.length; k++) {
        var n = parseInt(ids[k], 10);
        if (n < 1 || n > 3000000 || String(n) !== ids[k] || seen[n]) throw new Error("Invalid member");
        ids[k] = n | 0;
        seen[n] = true;
    }
    return ids;
}

function uzelMembers(model, key) {
    var group = {Text:"", QuantityElem:0, ListElem:null};
    uzelCheck(model.GetGroupElem(key, group));
    var ids = uzelArray(group.ListElem);
    if (group.QuantityElem != ids.length) throw new Error("Truncated group");
    return {name:String(group.Text), ids:ids};
}

function uzelMassData(model) {
    var rows = [], i;
    for (i = 1; i <= model.GetQuantityLoading(); i++) {
        var load = {Text:"", QuantityForceNode:0, QuantityForceElem:0};
        var mass = {QuantityData:0, ListData:null};
        uzelCheck(model.GetLoading(i, load));
        uzelCheck(model.GetLoadingMass(i, mass));
        if (mass.QuantityData != uzelArray(mass.ListData).length) throw new Error("Mass data truncated");
        rows.push("[" + uzelQuoted(load.Text) + "," + uzelNumber(load.QuantityForceNode) + "," +
                  uzelNumber(load.QuantityForceElem) + "," + uzelIds(mass.ListData) + "]");
    }
    return "[" + rows.join(",") + "]";
}

function uzelUpdate(engine, command, proof) {
    var fields = command.split("|");
    if (fields.length != 5 || fields[0] !== proof) throw new Error("Wrong editor session");
    var key = uzelList(fields[1], 1)[0], rigid = uzelList(fields[2], 1)[0];
    var old = uzelList(fields[3], 3000000), add = uzelList(fields[4], 512);
    var model = engine.GetModel(), count = model.GetQuantityGroupElem();
    if (key > count || add.length % 4) throw new Error("Invalid plate group");
    var current = uzelMembers(model, key);
    if (current.ids.join(",") !== old.join(",")) throw new Error("Group changed");
    var existing = {}, i;
    for (i = 0; i < old.length; i++) existing[old[i]] = true;
    for (i = 0; i < add.length; i++) {
        var e = {TypeElem:0, TypeRigid:0, Flag:0, QuantityNode:0, ListNode:null};
        uzelCheck(model.GetElem(add[i], e));
        if (existing[add[i]] || (e.Flag & 128) || e.TypeElem != 42 ||
            e.TypeRigid != rigid || e.QuantityNode != 3) throw new Error("Plate changed");
    }
    // Prefer a SCAD-owned VBArray when and only when its membership is exact.
    // Do not change the rigidity table or infer authorisation from it.
    var next = old.concat(add);
    var sortNum = function(a,b) { return a-b; };
    var target = next.slice(0).sort(sortNum).join(",");
    var section = {Text:"", Description:"", QuantityIdent:0, QuantityElem:0, ListElem:null};
    uzelCheck(model.GetRigid(rigid, section));
    if (section.QuantityElem != next.length ||
        uzelArray(section.ListElem).slice(0).sort(sortNum).join(",") !== target)
        throw new Error("No matching native member array");
    var editor = engine.GetEditor();
    if (!editor) throw new Error("No SCAD preprocessor editor");
    // Omit optional Text to preserve the original name even on lossy COM code pages.
    uzelCheck(editor.GroupElemUpdate(key, {ListElem:section.ListElem}));
    var check = uzelMembers(engine.GetModel(), key);
    if (count != model.GetQuantityGroupElem() || current.name !== check.name ||
        check.ids.sort(sortNum).join(",") !== target)
        throw new Error("SCAD group readback mismatch");
}

function uzelEdit(engine, fs, session) {
    var stage = "snapshot", stream = null;
    try {
        stream = fs.CreateTextFile(session.dir + "editor.local.json", false, false);
        uzelWrite(engine, stream);
        stream.Close();
        stream = null;
        stage = "masses";
        var loads = uzelMassData(engine.GetModel());
        stream = fs.CreateTextFile(session.dir + "masses.local.json", false, false);
        stream.Write(loads);
        stream.Close();
        stream = null;
        stage = "claim";
        var command = uzelExchange(session, "claim");
        if (command === "STOP") return;
        stage = "update";
        if (uzelMassData(engine.GetModel()) !== loads) throw new Error("Load or mass data changed");
        uzelUpdate(engine, command, session.proof);
        stage = "controls";
        if (uzelMassData(engine.GetModel()) !== loads) throw new Error("Load or mass data changed");
        stage = "ack";
        uzelCheck(uzelExchange(session, "applied"));
    } catch (problem) {
        try { if (stream) stream.Close(); } catch (ignored) {}
        try { uzelExchange(session, "error-" + stage); } catch (ignored2) {}
        throw new Error(stage + ": " + (problem.message || String(problem)));
    }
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
        var session = uzelSession(shell, fs, dir);
        if (session) {
            phase = "edit";
            uzelEdit(engine, fs, session);
            return;
        }
        var testRun = fs.FileExists(dir + "\\bridge-test.once");
        if (testRun) {
            dir = dir + "\\bridge-test";
            if (!fs.FolderExists(dir)) fs.CreateFolder(dir);
        }
        phase = "export";
        tmp = fs.BuildPath(dir, fs.GetTempName());
        stream = fs.CreateTextFile(tmp, false, false);
        uzelWrite(engine, stream, started, testRun);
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

// In-memory fixture. No HTTP, file writes, or SCAD components are used.
var files = new ActiveXObject("Scripting.FileSystemObject");
var plugin = files.OpenTextFile(WScript.Arguments(0), 1);
eval(plugin.ReadAll());
plugin.Close();

function nativeArray(ids) {
    var values = new ActiveXObject("Scripting.Dictionary");
    for (var k = 0; k < ids.length; k++) values.Add(k, ids[k]);
    return values.Items();
}

var members = [1, 2, 7], approved = [1, 2, 7, 11, 12, 13, 14];
var sectionIds = approved.slice(), calls = 0, deleted = false, fail = false, skip = false;
var model = {
    GetQuantityGroupElem:function(){return 1;},
    GetGroupElem:function(key, g){
        if (key !== 1) throw new Error("Wrong group");
        g.Text = "Original";
        g.ListElem = nativeArray(members);
        g.QuantityElem = members.length;
    },
    GetElem:function(id, e){
        e.TypeElem = 42;
        e.TypeRigid = 8;
        e.QuantityNode = 3;
        e.Flag = deleted ? 128 : 0;
    },
    GetRigid:function(id, r){
        if (id !== 8) throw new Error("Wrong rigidity");
        r.ListElem = nativeArray(sectionIds);
        r.QuantityElem = sectionIds.length;
    },
    GetQuantityLoading:function(){return 1;},
    GetLoading:function(i, l){l.Text = "L";l.QuantityForceNode = 2;l.QuantityForceElem = 4;},
    GetLoadingMass:function(i, m){m.QuantityData = 2;m.ListData = nativeArray([-0.5, 1]);}
};
var engine = {
    GetModel:function(){return model;},
    GetEditor:function(){return {GroupElemUpdate:function(key, g){
        calls++;
        if (key !== 1 || g.Text !== undefined || g.ListElem instanceof Array)
            throw new Error("Not an exact native update");
        if (fail) return "Rejected";
        if (!skip) members = g.ListElem.toArray();
    }};}
};
function denied(command, expected) {
    var rejected = false;
    try { uzelUpdate(engine, command, "proof"); } catch (problem) { rejected = true; }
    if (!rejected || calls !== expected) throw new Error("Unsafe command accepted");
}

var cmd = "proof|1|8|1,2,7|11,12,13,14";
denied(cmd.replace("proof", "wrong"), 0);
denied(cmd.replace("1,2,7", "1,2"), 0);
denied(cmd.replace("11,12", "11,11"), 0);
denied(cmd.replace("11,12", "1,12"), 0);
denied(cmd.replace("11,12", "0,12"), 0);
denied(cmd.replace("11,12", "11.1,12"), 0);
denied(cmd.replace("11,12", "011,12"), 0);
denied(cmd + ",15", 0);
deleted = true;
denied(cmd, 0);
deleted = false;
sectionIds[0] = 15;
denied(cmd, 0);
sectionIds[0] = 1;
fail = true;
denied(cmd, 1);
fail = false;
skip = true;
denied(cmd, 2);
skip = false;
uzelUpdate(engine, cmd, "proof");
if (members.join(",") !== approved.join(",") || calls !== 3) throw new Error("Bad delta");
denied(cmd, 3);
if (uzelMassData(model) !== '[["L",2,4,[-0.5,1]]]') throw new Error("Bad mass data");
WScript.Echo("Verified");

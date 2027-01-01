// Windows Script Host fixture for Plugin_Execute with a separate LOCALAPPDATA.
// Input rows come from a synthetic frame or from a local ScadAPI replay.
// This is not a measurement of SCAD++ COM calls.
var fixture = new ActiveXObject("Scripting.FileSystemObject");
var root = WScript.Arguments(0);
var installed = WScript.Arguments(1);
var env = new ActiveXObject("WScript.Shell").Environment("PROCESS");
if (env("UZEL_BRIDGE_HEADLESS") != "1" ||
    fixture.GetAbsolutePathName(root).toLowerCase() != env("LOCALAPPDATA").toLowerCase()) {
    throw new Error("Run this fixture through the isolated Python test.");
}
var cfg = fixture.OpenTextFile(fixture.BuildPath(root, "counts.txt"), 1);
var sizes = cfg.ReadLine().split(" ");
cfg.Close();
var nodeTable = fixture.OpenTextFile(fixture.BuildPath(root, "nodes.txt"), 1);
var elementTable = fixture.OpenTextFile(fixture.BuildPath(root, "elements.txt"), 1);
var source = fixture.OpenTextFile(installed, 1);
eval(source.ReadAll());
source.Close();

var mask = 0;
var model = {
    GetQuantityNode:function(){ return Number(sizes[0]); },
    GetQuantityElem:function(){ return Number(sizes[1]); },
    GetQuantityLoading:function(){ return Number(sizes[2]); },
    GetLoading:function(i,l){
        l.Text = "L" + i;
        l.QuantityForceNode = 0;
        l.QuantityForceElem = 1;
    },
    GetLoadingMass:function(i,m){
        m.QuantityData = 2;
        m.ListData = {toArray:function(){return [1, -0.5];}};
    },
    GetQuantityGroupElem:function(){return 1;},
    GetGroupElem:function(i,g) {
        if (i != 1) throw new Error("Unknown group");
        g.Text = "\u041A\u042D \"1\"";
        g.QuantityElem = 2;
        g.ListElem = {toArray:function(){return [1,2];}};
        return null;
    },
    GetNode:function(i,n) {
        var row = nodeTable.ReadLine().split(" ");
        if (row[0] == "-") { n.Flag = 128; return null; }
        n.x = Number(row[0]); n.y = Number(row[1]); n.z = Number(row[2]); mask = Number(row[3]);
        return null;
    },
    GetBound:function(i){ return mask; },
    GetElem:function(i,e) {
        var row = elementTable.ReadLine().split(" ");
        if (row[0] == "-") { e.Flag = 128; return null; }
        e.TypeElem = Number(row[0]); e.TypeRigid = Number(row[1]);
        var refs = [];
        for (var k = 2; k < row.length; k++) refs.push(Number(row[k]));
        e.QuantityNode = refs.length;
        e.ListNode = {toArray:function(){ return refs; }};
        return null;
    }
};
var view = {GetSelection:function(s){
    s.ListNode = {toArray:function(){return [1];}};
    s.ListElem = {toArray:function(){return [Number(sizes[1])];}};
}};
var host = {
    GetModel:function(){return model;},
    GetView:function(){return view;},
    SetProgress:function(done,total){if (done > total) throw new Error("progress");},
    Cancel:function(reason){WScript.Echo(reason);WScript.Quit(2);}
};
Plugin_Execute(host);
nodeTable.Close();
elementTable.Close();

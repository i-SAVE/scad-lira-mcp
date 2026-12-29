// Execute with cscript.exe //nologo tests\plugin_mock.js from this repository.
var files = new ActiveXObject("Scripting.FileSystemObject");
var source = files.OpenTextFile("scad\\Plugin.js", 1);
eval(source.ReadAll());
source.Close();

var model = {
    GetQuantityNode:function(){ return 3; },
    GetQuantityElem:function(){ return 2; },
    GetQuantityLoading:function(){ return 4; },
    GetNode:function(i,n){ n.x=i; n.z=2.5; n.Flag=i==2?128:0; return null; },
    GetBound:function(i){ return i==1?63:0; },
    GetElem:function(i,e){
        e.Flag=i==1?128:0; e.TypeElem=10; e.TypeRigid=7; e.QuantityNode=2;
        e.ListNode={toArray:function(){return [1,3];}};
        return null;
    }
};
var view = {GetSelection:function(s){s.ListElem={toArray:function(){return [2];}};}};
var engine = {GetModel:function(){return model;},GetView:function(){return view;}};
var text="";
uzelWrite(engine, {Write:function(s){text+=s;}});
WScript.Echo(text);

"use strict";

// Orthographic projection. Keep every identifier in the numbering of the snapshot.
class FrameView {
  constructor(canvas, pick) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.pick = pick;
    this.marks = true;
    this.numbers = false;
    this.reset();
    new ResizeObserver(() => this.draw()).observe(canvas);
    canvas.onpointerdown = e => {
      canvas.setPointerCapture(e.pointerId);
      this.drag = {x:e.clientX, y:e.clientY, a:this.az, b:this.tilt};
    };
    canvas.onpointermove = e => {
      if (!this.drag || !this.data) return;
      const dx = e.clientX-this.drag.x, dy = e.clientY-this.drag.y;
      if (Math.hypot(dx,dy) < 4) return;
      this.drag.moved = true;
      this.az = this.drag.a + dx/150;
      this.tilt = Math.min(Math.PI/2, Math.max(-1.5, this.drag.b+dy/150));
      document.querySelector("#projection").value = "iso";
      this.draw();
    };
    canvas.onpointerup = e => {
      if (this.drag && !this.drag.moved && this.data) this.locate(e.offsetX, e.offsetY);
      this.drag = null;
    };
    canvas.onpointercancel = () => this.drag = null;
    canvas.onwheel = e => { e.preventDefault(); this.scale(e.deltaY < 0 ? 1.12 : 1/1.12); };
  }

  load(data) {
    this.data = data;
    this.focus = null;
    this.nodes = new Map(data.model.nodes.map(n => [n.id, n]));
    this.elements = new Map(data.model.elements.map(e => [e.id, e]));
    this.selected = Object.fromEntries(Object.entries(data.model.selection).map(([k,v])=>[k,new Set(v)]));
    this.reset();
  }

  reset(name = "iso") {
    [this.az, this.tilt] = {iso:[.60,.45], xy:[0,Math.PI/2], xz:[0,0], yz:[Math.PI/2,0]}[name];
    this.zoom = 1;
    this.draw();
  }

  scale(factor) {
    this.zoom = Math.max(.3, Math.min(7,this.zoom*factor));
    this.draw();
  }

  locate(x, y) {
    for (const [left,top,w,h,focus] of this.tags) {
      if (x>=left && x<=left+w && y>=top && y<=top+h) return this.pick(focus);
    }
    let distance = 10, obj = null;
    for (const [id,p] of this.points) {
      const d = Math.hypot(p.x-x,p.y-y);
      if (d < distance) {distance = d; obj = {kind:"nodes",id};}
    }
    if (!obj) for (const [a,b,id] of this.edges) {
      const dx=b.x-a.x,dy=b.y-a.y;
      const t=Math.max(0,Math.min(1,((x-a.x)*dx+(y-a.y)*dy)/(dx*dx+dy*dy || 1)));
      const d = Math.hypot(a.x+t*dx-x,a.y+t*dy-y);
      if (d < distance) {distance = d; obj = {kind:"elements",id};}
    }
    this.pick(obj);
  }

  draw() {
    if (!this.data) return;
    const c=this.ctx, el=this.canvas, w=el.clientWidth, h=el.clientHeight;
    if (!w || !h) return;
    const small = h < 320, dpr = Math.min(devicePixelRatio, 2);
    el.width=w*dpr; el.height=h*dpr; c.scale(dpr,dpr);
    if (!this.nodes.size) {
      this.edges=[];this.tags=[];this.points=new Map();
      c.fillStyle="#516581";c.font="600 15px Segoe UI";c.textAlign="center";
      c.fillText("В снимке нет активных узлов",w/2,h/2+8);
      return;
    }
    const ca=Math.cos(this.az),sa=Math.sin(this.az),ct=Math.cos(this.tilt),st=Math.sin(this.tilt);
    function rotate([x,y,z]) {
      return {x:x*ca+y*sa,y:(x*sa-y*ca)*st-z*ct,d:(x*sa-y*ca)*ct+z*st};
    }
    let l=Infinity,r=-Infinity,t=Infinity,b=-Infinity;
    this.points=new Map();
    for (const [id,n] of this.nodes) {
      const p=rotate(n.xyz);
      l=Math.min(l,p.x); r=Math.max(r,p.x); t=Math.min(t,p.y); b=Math.max(b,p.y);
      this.points.set(id,p);
    }
    const outlines=(this.data.model.outlines||[]).map(line=>line.map(rotate));
    for (const line of outlines) for (const p of line) {
      l=Math.min(l,p.x); r=Math.max(r,p.x); t=Math.min(t,p.y); b=Math.max(b,p.y);
    }
    const scale=this.zoom*Math.min((w*(small?.68:.75))/Math.max(r-l,.01),
      (h*(small?.68:.70))/Math.max(b-t,.01));
    const fit=p=>({x:(p.x-(l+r)/2)*scale+w*.49,y:(p.y-(b+t)/2)*scale+h*(small?.552:.495),d:p.d});
    for (const [id,p] of this.points) this.points.set(id,fit(p));
    c.beginPath();
    for(const shape of outlines) shape.forEach((v,i)=>{
      const p=fit(v);
      if(i) c.lineTo(p.x,p.y); else c.moveTo(p.x,p.y);
    });
    c.strokeStyle="rgba(31,41,55,.38)"; c.lineWidth=.85; c.stroke();
    const line=(a,b,color,width)=>{
      c.strokeStyle=color; c.lineWidth=width; c.beginPath(); c.moveTo(a.x,a.y); c.lineTo(b.x,b.y); c.stroke();
    };
    const dot=(p,r,color)=>{
      c.fillStyle=color;c.beginPath();c.arc(p.x,p.y,r,0,Math.PI*2);c.fill();
    };
    const focus=(kind,id)=>this.focus?.kind===kind && this.focus.id===id;
    const marked={nodes:new Set(),elements:new Set()};
    if (this.marks) for (const issue of this.data.issues) {
      for (const k of ["nodes","elements"]) for (const id of issue[k]) marked[k].add(id);
    }
    const dense=this.nodes.size>800, size=dense?1:small?2:4.7;
    this.edges=[];this.tags=[];
    const faces=[];
    for (const [id,e] of this.elements) {
      const p=e.nodes.map(i=>this.points.get(i));
      if (p.some(pt=>!pt)) continue;
      if (p.length===4 && [42,44].includes(e.type)) [p[2],p[3]]=[p[3],p[2]];
      if (p.length===3 || p.length===4) faces.push([p,id]);
      if (p.length===2) this.edges.push([p[0],p[1],id]);
      else if (p.length<=4) p.forEach((v,i)=>this.edges.push([v,p[(i+1)%p.length],id]));
    }
    c.lineCap="round";
    for (const [face,id] of faces) {
      c.beginPath();face.forEach(p=>c.lineTo(p.x,p.y));c.closePath();
      c.fillStyle=focus("elements",id)?"#477cff60":"#8ca9d32e"; c.fill();
    }
    for (const [id,n] of this.nodes) {
      if (!n.bound || dense) continue;
      const p=this.points.get(id),s=small?4:9;
      c.beginPath();c.moveTo(p.x,p.y);
      c.lineTo(p.x-s,p.y+s*1.35);c.lineTo(p.x+s,p.y+s*1.35);c.closePath();
      c.fillStyle="#c8d8f6";c.strokeStyle="#4773b5";c.lineWidth=1.3;c.fill();c.stroke();
      line({x:p.x-1.4*s,y:p.y+s*1.7},{x:p.x+1.4*s,y:p.y+s*1.7},"#4773b5",1.3);
    }
    if (!dense) this.edges.sort(([a,b],[p,q])=>(a.d+b.d)-(p.d+q.d));
    for (const [a,b,id] of this.edges) {
      const chosen=focus("elements",id) || this.selected.elements.has(id);
      const bad=marked.elements.has(id);
      const color=chosen?"#2458df":bad?"#ed633d":"#485e7b";
      if (!dense) line(a,b,"#f8fbff",size+2);
      line(a,b,color,size+(bad||chosen?2:0));
      if (!dense && !small) line({x:a.x-1,y:a.y-1},{x:b.x-1,y:b.y-1},bad||chosen?"#ffffff55":"#a1b4cb",1.4);
    }
    for (const [id,p] of this.points) {
      const chosen=focus("nodes",id) || this.selected.nodes.has(id);
      const bad=marked.nodes.has(id);
      const color=chosen?"#2458df":bad?"#dd8710":"#334f70";
      if (chosen || bad) dot(p,small?8:15,color+"25");
      dot(p,(bad||chosen)?(small?4:7):size,color);
      if (!dense) dot(p,(bad||chosen)?size*.78:size*.52,"#fff");
      if (this.numbers && this.nodes.size<=800) {
        c.fillStyle="#102d56";c.font="600 11px Segoe UI";c.fillText(id,p.x+6,p.y-7);
      }
    }
    if (this.marks && !this.numbers) {
      for (const issue of this.data.issues.slice(0,small?4:12)) {
        const elem=issue.elements[0],id=elem||issue.nodes[0],kind=elem?"elements":"nodes";
        const nodes=elem?(this.elements.get(id)?.nodes||[]):[id];
        const pts=nodes.map(i=>this.points.get(i)).filter(Boolean);
        if (!pts.length) continue;
        const p={x:pts.reduce((s,n)=>s+n.x,0)/pts.length, y:pts.reduce((s,n)=>s+n.y,0)/pts.length};
        const name=(elem?"КЭ ":issue.nodes.length>1?"Узлы ":"Узел ")+(elem?id:issue.nodes.slice(0,2).join(", "));
        const chosen=focus(kind,id);
        const color=chosen?"#2458df":elem?"#cf4b27":"#ad6709";
        c.font=small?"600 10px Segoe UI":"600 13px Segoe UI";
        const width=c.measureText(name).width+(small?13:24),height=small?19:29;
        let x=Math.max(4,Math.min(w-width-4,p.x+(p.x<w*.45?-width-20:20)));
        let y=p.y+(p.y>h*.64?16:-height-16);
        y=Math.min(h-height-4,Math.max(small?37:80,y));
        if (this.tags.some(([tx,ty,tw,th])=>x<tx+tw&&x+width>tx&&y<ty+th&&y+height>ty)) continue;
        line(p,{x:x+width/2,y:y+height/2},color,1.15);
        c.beginPath();c.roundRect(x,y,width,height,small?6:9);
        c.fillStyle=chosen?"#2458df":"#fff";c.fill();
        c.strokeStyle=color;c.lineWidth=1.2;c.stroke();
        c.fillStyle=chosen?"white":color;c.fillText(name,x+(small?6.5:12),y+height*.65);
        this.tags.push([x,y,width,height,{kind,id}]);
      }
    }
    const origin={x:small?29:61,y:h-(small?22:55)},radius=small?13:26;
    for (const [v,letter,color] of [[[1,0,0],"X","#ce5545"],[[0,1,0],"Y","#248768"],[[0,0,1],"Z","#2458df"]]) {
      const u=rotate(v);
      if (Math.abs(u.x)+Math.abs(u.y)<.01) continue;
      const end={x:origin.x+u.x*radius,y:origin.y+u.y*radius};
      line(origin,end,color,1.8);dot(end,2,color);
      c.fillStyle=color;c.font=small?"bold 9px Segoe UI":"600 12px Segoe UI";
      c.fillText(letter,end.x+u.x*10-3,end.y+u.y*12+4);
    }
    dot(origin,3,"#557197");
  }
}

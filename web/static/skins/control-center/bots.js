// 控制中心皮肤：机器人——陶瓷外壳、黑玻璃面罩里的点阵表情、按物种的耳朵、悬浮推进器；头和手的姿态说明它在干什么。
// 从第七版原型移植。

export function createBots(kit, scene, env) {
  var T3 = kit.T3, UI = kit.UI, V2 = kit.V2, col = kit.col, add = kit.add, sh = kit.sh, rbox = kit.rbox, ctex = kit.ctex, additive = kit.additive, emis = kit.emis;
  var rrShape = kit.rrShape, rrPath = kit.rrPath, TX = kit.TX, phy = kit.phy, std = kit.std, MAT = kit.MAT, EM = kit.EM, FLAT = kit.FLAT;

  // ================= 机器人：陶瓷外壳、黑玻璃面罩里的点阵表情、悬浮推进器 =================
  var BG = (function(){
    var prof = [[.062,-.385],[.1,-.38],[.15,-.335],[.2,-.26],[.236,-.16],[.246,-.06],[.232,.02],[.196,.08],[.148,.112],[.108,.124],[.098,.14]].map(function(p){ return V2(p[0], p[1]); });
    var seam = new T3.CatmullRomCurve3(rrShape(.623, .483, .13).getPoints(14).map(function(p){ return new T3.Vector3(p.x, 0, p.y); }), true);
    function fin(b, h){ var s = new T3.Shape(); s.moveTo(-b/2, 0); s.lineTo(b/2, 0); s.quadraticCurveTo(b*.16, h*.62, 0, h); s.quadraticCurveTo(-b*.16, h*.62, -b/2, 0); var g = new T3.ExtrudeGeometry(s, {depth:.05, bevelEnabled:true, bevelThickness:.012, bevelSize:.012, bevelSegments:3, curveSegments:10}); g.translate(0, 0, -.025); return g; }
    return {
      torso:new T3.LatheGeometry(new T3.SplineCurve(prof).getPoints(40), 56), nozzle:new T3.CylinderGeometry(.078, .06, .05, 32, 1, true), jet:new T3.CircleGeometry(.058, 32),
      seam:new T3.TorusGeometry(.2468, .0035, 6, 72), band:new T3.TorusGeometry(.2375, .011, 10, 72), chest:new T3.TorusGeometry(.03, .0055, 8, 28), dot:new T3.CircleGeometry(.014, 16),
      neck:new T3.CylinderGeometry(.085, .096, .07, 28), collar:new T3.TorusGeometry(.099, .008, 8, 40),
      head:rbox(.62, .44, .48, .13, 7), face:new T3.ExtrudeGeometry(rrShape(.46, .27, .09), {depth:.01, bevelEnabled:true, bevelThickness:.006, bevelSize:.006, bevelSegments:3, curveSegments:14}), disp:new T3.PlaneGeometry(.44, .25),
      hseam:new T3.TubeGeometry(seam, 120, .0032, 6, true), pod:new T3.CylinderGeometry(.09, .09, .045, 36), podRing:new T3.TorusGeometry(.058, .006, 8, 36),
      hand:rbox(.1, .13, .085, .04, 4), cuff:new T3.CylinderGeometry(.04, .04, .03, 20), hit:new T3.SphereGeometry(.46, 12, 8),
      fox:fin(.17, .21), cat:fin(.15, .14), bear:new T3.CylinderGeometry(.085, .085, .06, 32), rabbit:new T3.CapsuleGeometry(.042, .2, 8, 16), chick:new T3.ConeGeometry(.035, .11, 16),
      stem:new T3.CylinderGeometry(.012, .012, .12, 8), leaf:new T3.SphereGeometry(.07, 18, 12), tip:new T3.SphereGeometry(.016, 10, 8), tdot:new T3.SphereGeometry(.022, 10, 8),
      screw:new T3.CylinderGeometry(.0075, .0075, .006, 10), lens:new T3.CylinderGeometry(.013, .013, .006, 16), lensRing:new T3.TorusGeometry(.015, .003, 6, 20), decal:new T3.PlaneGeometry(.11, .055),
      bow:new T3.ConeGeometry(.05, .11, 18), knot:new T3.SphereGeometry(.028, 14, 10), ring:new T3.RingGeometry(.47, .5, 64), plane:new T3.PlaneGeometry(1, 1)
    };
  })();
  var hitM = new T3.MeshBasicMaterial({visible:false});
  function drawFace(n, ex, colr, ph){
    var c = n.face.ctx, W = 160, Hh = 96, L = 50, Rr = 110, y = 46; c.globalAlpha = 1; c.shadowBlur = 0; c.fillStyle = "#000"; c.fillRect(0, 0, W, Hh);
    c.fillStyle = c.strokeStyle = colr; c.shadowColor = colr; c.shadowBlur = 10; c.lineCap = "round"; c.lineWidth = 7;
    function eye(cx, cy, w, h){ rrPath(c, cx - w/2, cy - h/2, w, h, Math.min(w, h)/2.2); c.fill(); }
    if (ex === "open" || ex === "wait"){ eye(L, y, 26, 36); eye(Rr, y, 26, 36); }
    else if (ex === "blink"){ eye(L, y + 3, 28, 6); eye(Rr, y + 3, 28, 6); }
    else if (ex === "focus"){ eye(L, y + 4, 28, 22); eye(Rr, y + 4, 28, 22); c.globalAlpha = .5; c.fillRect(22, 80, 30 + ph*38, 3); c.globalAlpha = 1; }
    else if (ex === "happy"){ [L, Rr].forEach(function(x){ c.beginPath(); c.arc(x, y + 9, 14, Math.PI*1.12, Math.PI*1.88); c.stroke(); }); c.lineWidth = 4; c.beginPath(); c.arc(80, 62, 9, .15*Math.PI, .85*Math.PI); c.stroke(); }
    else if (ex === "x"){ [L, Rr].forEach(function(x){ c.beginPath(); c.moveTo(x - 11, y - 11); c.lineTo(x + 11, y + 11); c.moveTo(x + 11, y - 11); c.lineTo(x - 11, y + 11); c.stroke(); }); }
    else if (ex === "sleep"){ c.globalAlpha = .5; eye(L, y + 10, 26, 5); eye(Rr, y + 10, 26, 5); c.globalAlpha = 1; }
    else if (ex === "think"){ eye(L + 5, y - 6, 24, 30); eye(Rr + 5, y - 6, 24, 30); for (var i = 0; i < 3; i++){ c.globalAlpha = i === ph ? 1 : .3; c.beginPath(); c.arc(64 + i*16, 82, 4, 0, 7); c.fill(); } c.globalAlpha = 1; }
    c.shadowBlur = 0; c.fillStyle = "rgba(0,0,0,.4)"; for (var gx = 3; gx < W; gx += 4) c.fillRect(gx, 0, 1, Hh); for (var gy = 3; gy < Hh; gy += 4) c.fillRect(0, gy, W, 1);
    n.face.t.needsUpdate = true;
  }
  // a：{ id, c 颜色, kind 耳朵, i 序号, name }
  function makeBot(a){
    var big = a.id === "butler", root = new T3.Group(), body = new T3.Group(), head = new T3.Group(), sc = big ? .98 : .8; root.add(body); body.add(head); body.scale.setScalar(sc); head.position.y = .42; scene.add(root);
    var shellM = big ? MAT.ivory : MAT.ceramic, cBase = col(a.c);
    var acc = phy({color:a.c, metalness:.35, roughness:.3, clearcoat:1, clearcoatRoughness:.08, roughnessMap:MAT.ceramic.roughnessMap}), led = emis(a.c, 2.6), jetM = emis(a.c, 5);
    function part(g, m, x, y, z, p){ return sh(add(g, m, x, y, z, p || body), true, true); }
    // 躯干
    part(BG.torso, shellM); add(BG.seam, MAT.rubber, 0, -.06, 0, body).rotation.x = Math.PI/2; add(BG.band, led, 0, -.152, 0, body).rotation.x = Math.PI/2;
    add(BG.chest, led, 0, .0, .2455, body); add(BG.dot, led, 0, .0, .2462, body);
    add(BG.nozzle, MAT.gun, 0, -.4, 0, body); add(BG.jet, jetM, 0, -.418, 0, body).rotation.x = Math.PI/2;
    part(BG.neck, MAT.rubber, 0, .165, 0); add(BG.collar, big ? MAT.gold : MAT.steel, 0, .135, 0, body).rotation.x = Math.PI/2;
    // 头：圆角方壳，正面嵌一块黑玻璃，表情是玻璃后面的点阵屏
    part(BG.head, shellM, 0, 0, 0, head); part(BG.face, MAT.glass, 0, 0, .236, head); add(BG.hseam, MAT.rubber, 0, -.075, 0, head);
    var face = ctex(160, 96); face.t.anisotropy = 4; var faceM = additive(new T3.MeshBasicMaterial({map:face.t, color:col("#ffffff", 2.3), fog:false})); add(BG.disp, faceM, 0, 0, .2535, head);
    [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(function(q){ add(BG.screw, MAT.steel, q[0]*.262, q[1]*.165, .2405, head).rotation.x = Math.PI/2; });
    add(BG.lens, MAT.glass, 0, .178, .2405, head).rotation.x = Math.PI/2; add(BG.lensRing, MAT.steel, 0, .178, .2415, head);
    var dc = ctex(128, 64), q2 = dc.ctx; q2.fillStyle = "#2a2f36"; q2.font = "700 40px " + UI; q2.textBaseline = "middle"; q2.fillText("XP-" + String(a.i + 1).padStart(2, "0"), 6, 24); q2.fillRect(6, 48, 84, 4); q2.fillStyle = a.c; q2.fillRect(96, 48, 24, 4);
    var dm = add(BG.decal, std({map:dc.t, transparent:true, roughness:.5, metalness:0, depthWrite:false, polygonOffset:true, polygonOffsetFactor:-2}), Math.sin(.75)*.2395, -.14, Math.cos(.75)*.2395, body); dm.rotation.set(.12, .75, 0, "YXZ");
    env.labels.push(function(){ q2.clearRect(0, 0, 128, 64); q2.fillStyle = "#2a2f36"; q2.font = "700 40px " + UI; q2.fillText("XP-" + String(a.i + 1).padStart(2, "0"), 6, 24); q2.fillRect(6, 48, 84, 4); q2.fillStyle = a.c; q2.fillRect(96, 48, 24, 4); dc.t.needsUpdate = true; });
    [-1, 1].forEach(function(sx){ part(BG.pod, acc, sx*.318, 0, 0, head).rotation.z = Math.PI/2; add(BG.podRing, led, sx*.3425, 0, 0, head).rotation.y = Math.PI/2; });
    function pair(g, x, y, rz, m){ [-1, 1].forEach(function(sx){ part(g, m || acc, sx*x, y, 0, head).rotation.z = -sx*rz; }); }
    if (a.kind === "fox") pair(BG.fox, .19, .2, .3); else if (a.kind === "cat") pair(BG.cat, .2, .2, .36);
    else if (a.kind === "bear") [-1, 1].forEach(function(sx){ part(BG.bear, acc, sx*.22, .215, 0, head).rotation.x = Math.PI/2; });
    else if (a.kind === "rabbit") pair(BG.rabbit, .12, .36, .13);
    else if (a.kind === "chick"){ part(BG.chick, acc, 0, .27, 0, head); pair(BG.chick, .06, .255, .42); }
    else if (a.kind === "sprout"){ part(BG.stem, acc, 0, .275, 0, head); [-1, 1].forEach(function(sx){ var l = part(BG.leaf, acc, sx*.075, .355, 0, head); l.scale.set(1.3, .3, .8); l.rotation.z = sx*.5; }); add(BG.tip, led, 0, .345, 0, head); }
    if (big){ [-1, 1].forEach(function(sx){ part(BG.bow, MAT.gold, sx*.068, .092, .205).rotation.z = sx*Math.PI/2; }); part(BG.knot, MAT.gold, 0, .092, .215); }
    var hands = [-1, 1].map(function(sx){ var h = new T3.Group(); h.position.set(sx*.36, -.1, .06); body.add(h); part(BG.hand, shellM, 0, 0, 0, h); add(BG.cuff, MAT.rubber, 0, .072, 0, h); return h; });
    var shell = add(BG.hit, hitM, 0, .12, 0, body); shell.userData.id = a.id;
    // 推进器的光、落在地上的光斑和影子、选中光环
    var jet = new T3.Sprite(additive(new T3.SpriteMaterial({map:TX.glow, color:col(a.c, .8), fog:false}))); jet.scale.set(.55, .55, 1); jet.position.y = -.47; body.add(jet);
    var blob = add(BG.plane, new T3.MeshBasicMaterial({map:TX.blob, transparent:true, depthWrite:false, opacity:.6, fog:false}), 0, .011, 0, root); blob.rotation.x = FLAT; blob.scale.set(1.25, 1.25, 1);
    var spill = add(BG.plane, additive(new T3.MeshBasicMaterial({map:TX.glow, color:col(a.c, .5), fog:false})), 0, .016, 0, root); spill.rotation.x = FLAT; spill.scale.set(1.5, 1.5, 1);
    var halo = add(BG.ring, additive(new T3.MeshBasicMaterial({color:col(a.c, 2.5), fog:false})), 0, .02, 0, root); halo.rotation.x = FLAT;
    var dots = [0, 1, 2].map(function(){ var d = add(BG.tdot, EM.white, 0, 0, 0, body); d.visible = false; return d; });
    var pack = [0, 1, 2].map(function(){ var d = new T3.Sprite(additive(new T3.SpriteMaterial({map:TX.glow, color:col(a.c, 2.4), fog:false}))); d.scale.set(.3, .3, 1); d.visible = false; scene.add(d); return d; });
    var parts = [acc, led, jetM, face.t, faceM, dc.t, jet.material, blob.material, spill.material, halo.material].concat(pack.map(function(d){ return d.material; }));
    a.n = {parts:parts,root:root, body:body, head:head, shell:shell, hands:hands, led:led, jetM:jetM, cBase:cBase, face:face, faceM:faceM, faceKey:"", jet:jet, blob:blob, spill:spill, halo:halo, dots:dots, pack:pack, sc:sc,
      x:a.home[0], z:a.home[1], tx:a.home[0], tz:a.home[1], h:.42, th:.42, mode:"sleep", err:false, busy:false, link:false, hp:[new T3.Vector3(-.36, -.1, .06), new T3.Vector3(.36, -.1, .06)], hr:new T3.Vector3()};
  }
  var tmpC = new T3.Color();
  // 卸下一个机器人：从场景里拿掉，释放它自己的材质与贴图（几何体是共用的，不释放）
  function dropBot(a){
    var n = a.n; scene.remove(n.root); n.pack.forEach(function(d){ scene.remove(d); });
    n.parts.forEach(function(p){ if (p && p.dispose) p.dispose(); });
  }
  // st：{ selected, dev, dockRing }
  function animBot(a, t, k, st){
    var reduce = env.reduce, selected = st.selected, god = st.dev;
    var n = a.n, m = n.mode, dx = n.tx - n.x, dz = n.tz - n.z, moving = Math.abs(dx) + Math.abs(dz) > .08, ph = a.i * 1.7, sleep = m === "sleep", tp = reduce ? 0 : t;
    n.x += dx*k; n.z += dz*k; n.h += ((moving ? Math.max(n.th, 1.0) : n.th) - n.h) * k;
    var bob = reduce ? 0 : sleep ? Math.sin(t*1.2 + ph)*.01 : m === "cheer" ? Math.abs(Math.sin(t*6))*.09 : Math.sin(t*2.1 + ph)*.04;
    n.root.position.set(n.x, 0, n.z); n.body.position.set(n.err && !reduce ? Math.sin(t*55)*.012 : 0, n.h + bob, 0);
    n.body.rotation.z += ((moving ? -dx*.16 : 0) - n.body.rotation.z)*k; n.body.rotation.x += ((moving ? dz*.1 : 0) - n.body.rotation.x)*k;
    n.body.rotation.y += ((moving ? Math.atan2(dx, Math.abs(dz) + .5)*.5 : 0) - n.body.rotation.y)*k;
    // 头的姿态说明它在干什么：低头干活、歪头想事、抬头等你
    var hr = n.hr;
    if (sleep) hr.set(.34, 0, 0); else if (n.err) hr.set(.22, Math.sin(tp*3)*.05, .12);
    else if (m === "tool") hr.set(.2 + Math.sin(tp*1.7 + ph)*.03, Math.sin(tp*.9 + ph)*.16, 0);
    else if (m === "think") hr.set(-.16, .3 + Math.sin(tp*.8 + ph)*.1, .14);
    else if (m === "wait") hr.set(-.08, 0, Math.sin(tp*2.2)*.09);
    else if (m === "cheer") hr.set(-.22, 0, Math.sin(tp*8)*.06);
    else hr.set(Math.sin(tp*.7 + ph)*.03, Math.sin(tp*.45 + ph)*.2, 0);
    n.head.rotation.x += (hr.x - n.head.rotation.x)*k; n.head.rotation.y += (hr.y - n.head.rotation.y)*k; n.head.rotation.z += (hr.z - n.head.rotation.z)*k;
    var L = n.hp[0], Rr = n.hp[1];
    if (sleep){ L.set(-.27, -.27, .08); Rr.set(.27, -.27, .08); }
    else if (m === "tool" && !n.err){ L.set(-.25, -.2 + Math.sin(tp*13)*.04, .34); Rr.set(.25, -.2 + Math.sin(tp*13 + Math.PI)*.04, .34); }
    else if (m === "think"){ L.set(-.36, -.1, .05); Rr.set(.17, .13, .33); }
    else if (m === "wait"){ L.set(-.36, -.1, .05); Rr.set(.43, .34 + Math.sin(tp*7)*.07, .1); }
    else if (m === "cheer"){ L.set(-.42, .4 + Math.sin(tp*9)*.05, .05); Rr.set(.42, .4 + Math.sin(tp*9 + 1)*.05, .05); }
    else { L.set(-.36, -.1 + Math.sin(tp*2.1 + ph + 1)*.012, .06); Rr.set(.36, -.1 + Math.sin(tp*2.1 + ph + 2)*.012, .06); }
    n.hands.forEach(function(h, i){ h.position.lerp(n.hp[i], k*1.6); h.rotation.z = (i ? -1 : 1) * (m === "cheer" || (m === "wait" && i) ? -.5 : .12); h.rotation.x = m === "tool" ? .9 : 0; });
    // 表情：只有变了才重画那张小屏
    var blink = !reduce && ((t*.37 + a.i*.31) % 1) > .965, ex = sleep ? "sleep" : n.err ? "x" : m === "cheer" ? "happy" : blink ? "blink" : m === "think" ? "think" : m === "tool" ? "focus" : m === "wait" ? "wait" : "open";
    var colr = n.err ? "#ff5a4d" : m === "wait" ? "#ffb454" : m === "cheer" ? "#7dffb8" : "#8fefff", fp = m === "think" ? Math.floor(tp*3) % 3 : m === "tool" && ex === "focus" ? Math.floor(tp*4) % 4 : 0, key = ex + colr + fp;
    if (key !== n.faceKey){ n.faceKey = key; drawFace(n, ex, colr, fp); }
    n.faceM.color.setScalar(sleep ? .9 : 2.3 + (m === "wait" && !reduce ? Math.sin(t*6)*.7 : 0));
    var pulse = sleep ? .35 + (reduce ? 0 : Math.sin(t*1.4 + ph)*.2) : n.err ? 2.2 : m === "tool" ? 3 + (reduce ? 0 : Math.sin(t*6)*.9) : m === "wait" ? 2.4 + (reduce ? 0 : Math.sin(t*6)*1.6) : 2.2;
    n.led.color.copy(n.err ? tmpC.set("#ff5a4d") : m === "wait" ? tmpC.set("#ffb454") : n.cBase).multiplyScalar(pulse);
    n.jetM.color.copy(n.cBase).multiplyScalar(sleep ? .5 : moving ? 9 : 5); n.jet.material.opacity = sleep ? .12 : .9; n.jet.scale.setScalar(sleep ? .3 : moving ? .8 : .55);
    n.spill.material.opacity = sleep ? .1 : Math.max(.12, .75 - n.h*.42); n.blob.material.opacity = .62 - Math.min(.38, n.h*.3); n.blob.scale.setScalar(1.05 + n.h*.35);
    n.halo.visible = selected === a.id || (!sleep && god); n.halo.material.color.copy(selected === a.id ? tmpC.set("#ffffff") : n.cBase).multiplyScalar(selected === a.id ? 3 : 1.6); n.halo.scale.setScalar(m === "tool" && !reduce ? 1 + Math.sin(t*5)*.06 : 1);
    n.dots.forEach(function(d, i){ d.visible = m === "think"; if (d.visible) d.position.set(Math.cos(tp*2.4 + i*2.09)*.22, .82, Math.sin(tp*2.4 + i*2.09)*.22); });
    if (st.dockRing) st.dockRing.color.copy(n.cBase).multiplyScalar(sleep && !moving ? 2.4 + (reduce ? 0 : Math.sin(t*1.4 + ph)*.9) : .5);
  }

  return { make: makeBot, anim: animBot, drop: dropBot };
}

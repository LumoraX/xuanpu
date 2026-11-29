// 控制中心皮肤：舱室——灯光、甲板、舱壁与窗、大屏外框、待命舱、指挥台、全息核心、四个工位、窗外行星、浮尘。
// 从第七版原型移植；待命舱改成由名册决定谁住哪个舱。

import { DESKS, BAYS, SIDE_PADS, DOCK_Z } from "./model.js";

export function buildRoom(kit, FX, scene, env) {
  var T3 = kit.T3, R = kit.R, UI = kit.UI, V2 = kit.V2, col = kit.col, add = kit.add, sh = kit.sh, rbox = kit.rbox, ctex = kit.ctex, additive = kit.additive, emis = kit.emis;
  var rrPath = kit.rrPath, boxUV = kit.boxUV, rng = kit.rng, TX = kit.TX, std = kit.std, rep = kit.rep, MAT = kit.MAT, EM = kit.EM, CY = kit.CY, WARM = kit.WARM, FLAT = kit.FLAT;

  // ================= 灯光 =================
  // 主光从左前上方打下来（带柔和阴影），右侧一盏冷色补光；其余的光来自环境：顶上的灯箱、灯带、大屏
  var key = new T3.SpotLight(0xfff0dc, 1700, 70, .56, .85, 2); key.position.set(-6.5, 13, 5.5); key.target.position.set(0, 0, -5.4);
  key.castShadow = true; key.shadow.mapSize.set(2048, 2048); key.shadow.camera.near = 6; key.shadow.camera.far = 34; key.shadow.bias = -.0004; key.shadow.radius = 4.5; key.shadow.blurSamples = 14; scene.add(key, key.target);
  var cool = new T3.SpotLight(0x9cc6ff, 800, 60, .62, .9, 2); cool.position.set(8.5, 11, 3); cool.target.position.set(1, 0, -6); scene.add(cool, cool.target);
  scene.add(new T3.HemisphereLight(0x8fb4e6, 0x1a1410, .5));
  var TICK = [], LABELS = [];   // 每帧要动的东西；字体到了以后要重画的标牌

  // ================= 地面：抛光的深色甲板，带真实倒影 =================
  var floorM = std({map:rep(TX.floorA, 34/2.4, 26/2.4), normalMap:rep(TX.floorN, 34/2.4, 26/2.4), normalScale:V2(.75, .75), roughnessMap:rep(TX.floorR, 34/2.4, 26/2.4), roughness:1, metalness:0, envMapIntensity:.22});
  floorM.onBeforeCompile = function(s){ Object.assign(s.uniforms, FX.floorU);
    s.vertexShader = "varying vec3 vWP;\n" + s.vertexShader.replace("#include <begin_vertex>", "#include <begin_vertex>\nvWP = (modelMatrix * vec4(transformed, 1.0)).xyz;");
    s.fragmentShader = "uniform sampler2D tRefl, tSm; uniform mat4 uReflM; uniform float uReflK; varying vec3 vWP;\n" + s.fragmentShader
      .replace("#include <roughnessmap_fragment>", "#include <roughnessmap_fragment>\nroughnessFactor = clamp(roughnessFactor * (.62 + .85 * texture2D(tSm, vWP.xz * .043).g), .06, 1.);")
      .replace("#include <opaque_fragment>", [
        "{ vec4 rc = uReflM * vec4(vWP, 1.0); vec3 wn = inverseTransformDirection(normal, viewMatrix);",
        "  vec2 ruv = rc.xy / rc.w + wn.xz * .045; float lod = clamp(roughnessFactor * 9. - .5, 0., 4.5), sp = .0015 * exp2(lod);",
        "  vec3 rf = (textureLod(tRefl, ruv, lod).rgb * 2. + textureLod(tRefl, ruv + vec2(sp, sp * .6), lod).rgb + textureLod(tRefl, ruv - vec2(sp, sp * .6), lod).rgb + textureLod(tRefl, ruv + vec2(-sp, sp * 1.4), lod).rgb + textureLod(tRefl, ruv + vec2(sp, -sp * 1.4), lod).rgb) / 6.;",
        "  float ndv = saturate(dot(normal, normalize(vViewPosition))), fr = .13 + .87 * pow(1. - ndv, 5.), gl = 1. - roughnessFactor;",
        "  outgoingLight += rf * fr * gl * gl * 1.25 * uReflK; }",
        "#include <opaque_fragment>"].join("\n")); };
  var floor = add(new T3.PlaneGeometry(34, 26), floorM, 0, 0, -1); floor.rotation.x = FLAT; floor.receiveShadow = true; FX.reflHide.push(floor);
  function onFloor(w, d, m, x, z, y){ var o = add(new T3.PlaneGeometry(w, d), m, x, y || .008, z); o.rotation.x = FLAT; return o; }
  function pool(c, k, size, x, z, y){ return onFloor(size, size, additive(new T3.MeshBasicMaterial({map:TX.glow, color:col(c, k), fog:false})), x, z, y || .01); }
  // 嵌在地里的导光条，和甲板上的喷字
  [-3.5, 3.5].forEach(function(x){ add(new T3.BoxGeometry(.03, .012, 9.2), EM.cyLo, x, .003, 3.1); for (var k = 0; k < 5; k++) add(new T3.BoxGeometry(.3, .012, .03), EM.cyLo, x + (x < 0 ? .15 : -.15), .003, -1.2 + k*2); });
  (function(){ var r = add(new T3.RingGeometry(3.06, 3.09, 128), EM.cyLo, 0, .006, -5.2); r.rotation.x = FLAT;
    var st = ctex(1024, 192), draw = function(){ var c = st.ctx; c.clearRect(0, 0, 1024, 192); c.fillStyle = "#fff"; c.textBaseline = "middle"; c.font = "700 120px " + UI; c.fillText("玄圃", 20, 100); c.font = "600 84px " + UI; c.fillText("OPS-01", 300, 78); c.font = "500 34px " + UI; c.fillText("COMMAND DECK  ·  BUTLER STATION", 302, 150);
      c.globalCompositeOperation = "destination-out"; var rr = rng(5); for (var i = 0; i < 900; i++){ c.globalAlpha = rr()*.8; c.fillRect(rr()*1024, rr()*192, 2 + rr()*22, 1 + rr()*3); } c.globalCompositeOperation = "source-over"; c.globalAlpha = 1; st.t.needsUpdate = true; };
    LABELS.push(draw); onFloor(5.6, 1.05, std({map:st.t, transparent:true, opacity:.34, color:0xa9b6c4, roughness:.7, metalness:0, depthWrite:false}), 0, 1.25, .004); })();

  // ================= 舱体：墙、顶、窗 =================
  function hullBox(w, h, d, x, y, z, m){ var o = add(boxUV(new T3.BoxGeometry(w, h, d), w, h, d, 2), m || MAT.hull, x, y, z); o.receiveShadow = true; return o; }
  var glassRefl = additive(new T3.ShaderMaterial({uniforms:{tCube:{value:null}, uK:{value:.5}, tSm:{value:TX.microR}},
    vertexShader:"varying vec3 vWN, vWP; varying vec2 vUv; void main(){ vUv = uv; vec4 w = modelMatrix * vec4(position, 1.); vWP = w.xyz; vWN = normalize(mat3(modelMatrix) * normal); gl_Position = projectionMatrix * viewMatrix * w; }",
    fragmentShader:"uniform samplerCube tCube; uniform sampler2D tSm; uniform float uK; varying vec3 vWN, vWP; varying vec2 vUv; void main(){ vec3 V = normalize(vWP - cameraPosition), N = normalize(vWN); float f = .04 + .96 * pow(1. - max(dot(-V, N), 0.), 5.); vec3 c = min(textureCube(tCube, reflect(V, N)).rgb, vec3(6.)); gl_FragColor = vec4(c * f * uK * (.55 + .8 * texture2D(tSm, vUv * 1.7).g), 1.); }"}));
  var screenGlass = glassRefl.clone(); screenGlass.uniforms.uK.value = .1;
  hullBox(15.6, 10.4, .4, 0, 5.2, -8.9);
  [-1, 1].forEach(function(sx){
    hullBox(3.8, 1.3, .4, sx*9.7, .65, -8.9); hullBox(3.8, 1.8, .4, sx*9.7, 9.5, -8.9); hullBox(2.4, 10.4, .4, sx*12.8, 5.2, -8.9);
    add(rbox(.18, 7.5, .34, .03), MAT.trim, sx*7.82, 4.95, -8.74); add(rbox(.18, 7.5, .34, .03), MAT.trim, sx*11.58, 4.95, -8.74); add(rbox(3.94, .18, .34, .03), MAT.trim, sx*9.7, 1.32, -8.74); add(rbox(3.94, .18, .34, .03), MAT.trim, sx*9.7, 8.58, -8.74); add(rbox(.09, 7.3, .2, .02), MAT.trim, sx*9.7, 4.95, -8.78);
    add(new T3.PlaneGeometry(3.7, 7.2), glassRefl, sx*9.7, 4.95, -8.82);
    hullBox(.4, 10.4, 22, sx*13.8, 5.2, 1.9); [-5, -1, 3, 7].forEach(function(z){ add(new T3.BoxGeometry(.03, 7.4, .05), EM.cyLo, sx*13.58, 4.9, z); add(rbox(.3, 8.6, .5, .04), MAT.trim, sx*13.5, 5, z + 1.2); });
  });
  hullBox(28, .4, 22, 0, 10.6, 1.9, MAT.hullD); hullBox(28, 10.4, .4, 0, 5.2, 12.9, MAT.hullD);
  // 顶上的大灯箱：不直接入镜，但所有有光泽的表面都映着它
  add(new T3.PlaneGeometry(13, 6.5), emis("#e8f0ff", 5.5), 0, 10.38, 1.6).rotation.x = Math.PI/2;
  [-1, 1].forEach(function(sx){ add(new T3.PlaneGeometry(1.2, 9), emis("#cfe2ff", 3), sx*9, 10.38, 1.6).rotation.x = Math.PI/2; });
  [3.4, 7.2].forEach(function(y){ add(new T3.BoxGeometry(22, .06, .05), EM.warmLo, 0, y, 12.68); });
  add(new T3.PlaneGeometry(13, 4.2), emis("#e4ecff", 2.4), 0, 5.4, 12.66).rotation.y = Math.PI;

  // ================= 大屏的外框结构、匠人的待命舱 =================
  add(new T3.BoxGeometry(16.6, 5.7, .12), MAT.black, 0, 4.95, -8.62);
  sh(hullBox(17, .72, 1.0, 0, 8.18, -8.2, MAT.hullD), false); add(rbox(17, .07, 1.04, .02), MAT.trim, 0, 7.8, -8.2);
  [7.66, 2.33].forEach(function(y){ add(new T3.BoxGeometry(16.3, .03, .03), EM.cy, 0, y, -8.5); });
  (function(){ var b = ctex(1024, 96), draw = function(){ var c = b.ctx; c.clearRect(0, 0, 1024, 96); c.fillStyle = "#000"; c.fillRect(0, 0, 1024, 96); c.fillStyle = "#cfefff"; c.textAlign = "center"; c.textBaseline = "middle"; c.font = "700 52px " + UI; var s = "玄 圃   ·   X U A N P U   C O N T R O L"; c.fillText(s, 512, 50); b.t.needsUpdate = true; };
    LABELS.push(draw); add(new T3.PlaneGeometry(4.2, .39), additive(new T3.MeshBasicMaterial({map:b.t, color:col("#ffffff", 1.5)})), 0, 8.2, -7.695); })();
  sh(add(rbox(17, .14, 1.0, .03), MAT.trim, 0, 2.17, -8.2)); add(new T3.BoxGeometry(17, 2.1, .1), MAT.black, 0, 1.05, -8.66);
  [-8.3, -5.45, -2.7, 0, 2.7, 5.45, 8.3].forEach(function(x){ sh(hullBox(.44, 2.1, .78, x, 1.05, -8.31, MAT.hullD)); add(rbox(.5, .1, .84, .02), MAT.trim, x, .05, -8.3); add(new T3.BoxGeometry(.018, 1.5, .018), EM.cyLo, x, 1.1, -7.915); });
  var coneM = additive(new T3.ShaderMaterial({uniforms:{uC:{value:col(WARM, .2)}}, side:T3.DoubleSide,
    vertexShader:"varying vec3 vN, vV; varying float vH; void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); vH = uv.y; gl_Position = projectionMatrix * mv; }",
    fragmentShader:"uniform vec3 uC; varying vec3 vN, vV; varying float vH; void main(){ float e = pow(abs(dot(normalize(vN), normalize(vV))), 2.4); gl_FragColor = vec4(uC * e * vH * vH, 1.); }"}));
  var hazT = (function(){ var x = ctex(256, 256), c = x.ctx, r = rng(8); c.translate(128, 128); for (var i = 0; i < 40; i++){ c.fillStyle = i % 2 ? "rgba(255,196,60,.85)" : "rgba(12,13,15,.85)"; c.beginPath(); c.moveTo(0, 0); c.arc(0, 0, 124, i/40*6.2832, (i + 1)/40*6.2832 + .01); c.fill(); }
    c.globalCompositeOperation = "destination-out"; c.beginPath(); c.arc(0, 0, 104, 0, 7); c.fill(); for (i = 0; i < 260; i++){ c.globalAlpha = r()*.9; c.fillRect((r() - .5)*256, (r() - .5)*256, 1 + r()*9, 1 + r()*2); } return x.t; })();
  var hazM = std({map:hazT, transparent:true, opacity:.5, roughness:.6, metalness:0, depthWrite:false});
  // 大屏底座前沿的一排状态灯、顶梁下的筒灯
  (function(){ var x = ctex(1024, 8), c = x.ctx, r = rng(4); c.fillStyle = "#000"; c.fillRect(0, 0, 1024, 8); for (var i = 0; i < 128; i++){ var v = r(); c.fillStyle = v < .08 ? "#ffb454" : v < .5 ? "#58dcff" : "#12303c"; c.fillRect(i*8 + 1, 2, 5, 4); }
    add(new T3.PlaneGeometry(16.6, .03), additive(new T3.MeshBasicMaterial({map:x.t, color:col("#ffffff", 1.6)})), 0, 2.17, -7.695);
    for (i = -5; i <= 5; i++){ add(new T3.CylinderGeometry(.05, .05, .012, 20), EM.white, i*1.5, 7.762, -7.95); add(new T3.CylinderGeometry(.07, .07, .014, 20), MAT.steel, i*1.5, 7.766, -7.95); } })();
  // 后墙六个舱位：结构固定，谁住在哪个舱由名册决定（亮起本人的颜色、标牌写名字）；空舱写 VACANT
  var bays = BAYS.map(function(x, i){
    var z = DOCK_Z;
    sh(add(new T3.CylinderGeometry(.5, .54, .05, 48), MAT.trim, x, .025, z), false); add(new T3.CylinderGeometry(.36, .36, .012, 40), MAT.rubber, x, .054, z);
    var ringM = emis("#3a4654", 1), ring = add(new T3.RingGeometry(.41, .44, 64), ringM, x, .053, z); ring.rotation.x = FLAT;
    add(rbox(.62, 1.75, .1, .03), MAT.gun, x, 1.0, -8.58); var strip = emis(WARM, 3.2); add(new T3.BoxGeometry(.05, 1.25, .02), strip, x, 1.05, -8.522);
    var arm = sh(add(new T3.TorusGeometry(.52, .02, 10, 64, 4.18), MAT.steel, x, .62, z)); arm.rotation.set(Math.PI/2, 0, 2.62); add(rbox(.08, .05, .5, .015), MAT.gun, x, .62, -8.3);
    add(new T3.CylinderGeometry(.075, .075, .02, 24), EM.warm, x, 2.095, -7.95); add(new T3.ConeGeometry(.85, 2.0, 40, 1, true), coneM, x, 1.09, -7.95);
    var pl = new T3.PointLight(0xffb070, 2.6, 3.4, 2); pl.position.set(x, 1.85, -7.75); scene.add(pl); pool(WARM, .16, 2.2, x, z);
    var tg = ctex(320, 48), who = { name: "", c: null };
    var draw = function(){ var q = tg.ctx; q.fillStyle = "#000"; q.fillRect(0, 0, 320, 48); q.fillStyle = who.name ? "#ffe2bd" : "#55616e"; q.textAlign = "center"; q.textBaseline = "middle"; q.font = "700 30px " + UI;
      var label = "D-0" + (i + 1) + "  " + (who.name ? (who.name.length > 6 ? who.name.slice(0, 6) + "…" : who.name) : "VACANT"); q.fillText(label, 160, 25); tg.t.needsUpdate = true; };
    LABELS.push(draw); add(new T3.PlaneGeometry(.75, .1125), additive(new T3.MeshBasicMaterial({map:tg.t, color:col("#ffffff", 1.2)})), x, 2.17, -7.695);
    onFloor(1.62, 1.62, hazM, x, z, .005);
    return { x: x, ring: ringM, strip: strip, light: pl, set: function(name, c){ who.name = name || ""; who.c = c || null; ringM.color.copy(col(c || "#3a4654", c ? 2.2 : 1)); strip.color.copy(col(WARM, name ? 3.2 : .9)); pl.intensity = name ? 2.6 : .6; draw(); } };
  });
  // 两侧墙边的待命台：后墙住满以后才用，用到才建
  var pads = [];
  function pad(i){
    if (pads[i]) return pads[i];
    var p = SIDE_PADS[i], x = p[0], z = p[1];
    sh(add(new T3.CylinderGeometry(.5, .54, .05, 48), MAT.trim, x, .025, z), false); add(new T3.CylinderGeometry(.36, .36, .012, 40), MAT.rubber, x, .054, z);
    var ringM = emis("#3a4654", 1), ring = add(new T3.RingGeometry(.41, .44, 64), ringM, x, .053, z); ring.rotation.x = FLAT; onFloor(1.62, 1.62, hazM, x, z, .005);
    pads[i] = { ring: ringM, set: function(name, c){ ringM.color.copy(col(c || "#3a4654", c ? 2.2 : 1)); } };
    return pads[i];
  }
  var docks = {
    // layout：{ 包名: [x, z, 舱位序号] }；names/colors：{ 包名: 名字 / 颜色 }
    assign: function(layout, names, colors){
      var byIdx = {}; Object.keys(layout).forEach(function(k){ byIdx[layout[k][2]] = k; });
      bays.forEach(function(b, i){ var k = byIdx[i]; b.set(k ? names[k] || k : "", k ? colors[k] : null); });
      for (var i = 0; i < SIDE_PADS.length; i++){ var k = byIdx[BAYS.length + i]; if (k) pad(i).set(names[k] || k, colors[k]); else if (pads[i]) pads[i].set("", null); }
    },
    ring: function(layout, key){ var e = layout[key]; if (!e) return null; return e[2] < BAYS.length ? bays[e[2]].ring : (pads[e[2] - BAYS.length] || {}).ring || null; },
  };

  // ================= 指挥台 =================
  (function(){ var P = [[0,0],[2.5,0],[2.52,.03],[2.47,.075],[2.34,.115],[2.3,.12],[0,.12]].map(function(p){ return V2(p[0], p[1]); });
    var m = std({color:0x2a3038, metalness:.92, roughness:.4, roughnessMap:rep(TX.microR, 8, 2), normalMap:rep(TX.brushN, 1, 10), normalScale:V2(.3, .3)}); sh(add(new T3.LatheGeometry(P, 128), m, 0, 0, -5.2), false);
    var d = add(new T3.CircleGeometry(2.28, 96), MAT.glass, 0, .1215, -5.2); d.rotation.x = FLAT; d.receiveShadow = true;
    var r = add(new T3.RingGeometry(2.1, 2.15, 128), EM.cy, 0, .124, -5.2); r.rotation.x = FLAT;
    var dial = ctex(1024, 1024), c = dial.ctx; c.translate(512, 512); c.strokeStyle = "#7fe6ff"; c.fillStyle = "#7fe6ff";
    for (var i = 0; i < 180; i++){ var a = i/180*Math.PI*2, big = i % 15 === 0, mid = i % 5 === 0, r0 = 404, r1 = big ? 372 : mid ? 386 : 394; c.globalAlpha = big ? 1 : mid ? .7 : .4; c.lineWidth = big ? 3 : 1.6; c.beginPath(); c.moveTo(Math.cos(a)*r0, Math.sin(a)*r0); c.lineTo(Math.cos(a)*r1, Math.sin(a)*r1); c.stroke(); }
    c.globalAlpha = .5; c.lineWidth = 1.5; [300, 190].forEach(function(rr){ c.beginPath(); c.arc(0, 0, rr, 0, 7); c.stroke(); }); c.globalAlpha = .28; c.setLineDash([3, 9]); c.beginPath(); c.arc(0, 0, 250, 0, 7); c.stroke(); c.setLineDash([]);
    for (i = 0; i < 4; i++){ c.globalAlpha = .5; c.rotate(Math.PI/2); c.fillRect(200, -1, 96, 2); }
    var dm = additive(new T3.MeshBasicMaterial({map:dial.t, color:col("#ffffff", .85)})), dd = add(new T3.CircleGeometry(2.28, 96), dm, 0, .1235, -5.2); dd.rotation.x = FLAT; pool(CY, .1, 7.5, 0, -5.2);
  })();
  (function(){ var band = add(new T3.RingGeometry(3.2, 3.62, 128, 1), std({color:0x4a515c, metalness:.95, roughness:.34, roughnessMap:rep(TX.microR, 6, 6), normalMap:rep(TX.brushN, 8, 8), normalScale:V2(.35, .35)}), 0, .004, -5.2); band.rotation.x = FLAT; band.receiveShadow = true;
    for (var i = 0; i < 24; i++){ var a = i/24*Math.PI*2; add(new T3.CylinderGeometry(.022, .022, .01, 12), i % 6 === 0 ? EM.cy : EM.cyLo, Math.cos(a)*3.41, .008, -5.2 + Math.sin(a)*3.41); }
  })();
  var alertRing = add(new T3.RingGeometry(2.6, 2.74, 128), additive(new T3.MeshBasicMaterial({color:col("#ff5a3c", 4), fog:false})), 0, .014, -5.2); alertRing.rotation.x = FLAT;
  var alertGlow = pool("#ff4a2c", .5, 9.5, 0, -5.2, .012);

  // ================= 全息核心 =================
  var core = new T3.Group(); core.position.set(0, 1.56, -6.4); scene.add(core);
  (function(){ var P = [[0,0],[.6,0],[.62,.04],[.52,.09],[.36,.4],[.4,.47],[.47,.5],[.47,.57],[.38,.6],[0,.6]].map(function(p){ return V2(p[0], p[1]); });
    sh(add(new T3.LatheGeometry(P, 64), MAT.gun, 0, 0, -6.4)); add(new T3.TorusGeometry(.47, .012, 8, 64), MAT.steel, 0, .535, -6.4).rotation.x = Math.PI/2;
    add(new T3.CircleGeometry(.34, 48), emis(CY, 4), 0, .603, -6.4).rotation.x = FLAT;
    var gm = additive(new T3.ShaderMaterial({uniforms:{uT:{value:0}, uC:{value:col(CY, 1.5)}, tN:{value:TX.noise}}, side:T3.DoubleSide,
      vertexShader:"varying vec3 vN, vV, vP; void main(){ vP = position; vec4 mv = modelViewMatrix * vec4(position, 1.); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }",
      fragmentShader:["uniform float uT; uniform vec3 uC; uniform sampler2D tN; varying vec3 vN, vV, vP;",
        "void main(){ vec3 p = normalize(vP); float ndv = abs(dot(normalize(vN), normalize(vV))), fr = pow(1. - ndv, 2.4);",
        "  float lat = asin(clamp(p.y, -1., 1.)), lon = atan(p.z, p.x) + uT * .22; vec2 uv = vec2(lon / 6.2831853, lat / 3.1415927 + .5);",
        "  float grid = max(smoothstep(.93, 1., abs(sin(lat * 9.))), smoothstep(.95, 1., abs(sin(lon * 6.)))) * .32;",
        "  float land = smoothstep(.5, .54, texture2D(tN, uv * vec2(2., 1.)).g * .65 + texture2D(tN, uv * vec2(6., 3.)).r * .35);",
        "  vec2 dq = fract(uv * vec2(110., 55.)) - .5; float dots = smoothstep(.36, .2, length(dq)) * land;",
        "  float scan = smoothstep(.0, .06, fract(p.y * 1.4 - uT * .22)) * smoothstep(.14, .06, fract(p.y * 1.4 - uT * .22));",
        "  float back = gl_FrontFacing ? 1. : .28;",
        "  gl_FragColor = vec4(uC * (fr * 1.5 + grid + dots * 1.2 + scan * .7) * back * (.9 + .1 * sin(uT * 31.)), 1.); }"].join("\n")}));
    var globe = add(new T3.SphereGeometry(.46, 64, 40), gm, 0, 0, 0, core);
    var rA = add(new T3.TorusGeometry(.68, .005, 6, 128), emis(CY, 2.6), 0, 0, 0, core), rB = add(new T3.TorusGeometry(.58, .005, 6, 128), emis("#ffd27a", 2.6), 0, 0, 0, core);
    var beamM = additive(new T3.ShaderMaterial({uniforms:{uC:{value:col(CY, .5)}}, side:T3.DoubleSide, vertexShader:coneM.vertexShader, fragmentShader:"uniform vec3 uC; varying vec3 vN, vV; varying float vH; void main(){ float e = pow(abs(dot(normalize(vN), normalize(vV))), 1.6); gl_FragColor = vec4(uC * e * (1. - vH) * (1. - vH), 1.); }"}));
    add(new T3.CylinderGeometry(.5, .33, .62, 40, 1, true), beamM, 0, .91, -6.4);
    var cg = new T3.Sprite(additive(new T3.SpriteMaterial({map:TX.glow, color:col(CY, .5), fog:false}))); cg.scale.set(3, 3, 1); core.add(cg);
    TICK.push(function(t){ gm.uniforms.uT.value = t; rA.rotation.x = 1.25; rA.rotation.y = t*.5; rB.rotation.x = .45; rB.rotation.z = -t*.38; });
  })();

  // ================= 四个工位 =================
  function deskUI(x, pl, seed){ var c = x.ctx, r = rng(seed), i; c.clearRect(0, 0, 512, 128); c.fillStyle = "#000"; c.fillRect(0, 0, 512, 128); c.strokeStyle = pl.c; c.fillStyle = pl.c; c.lineWidth = 1.5;
    for (i = 0; i < 36; i++){ c.globalAlpha = r() < .2 ? .9 : .28; rrPath(c, 14 + (i % 12)*15, 62 + ((i / 12) | 0)*18, 11, 13, 2); c.fill(); }
    c.globalAlpha = .7; c.beginPath(); for (i = 0; i <= 60; i++){ var yy = 30 + Math.sin(i*.5 + seed)*9*r() - Math.sin(i*.17)*8; if (i) c.lineTo(14 + i*2.9, yy); else c.moveTo(14, yy); } c.stroke();
    c.globalAlpha = .5; rrPath(c, 206, 12, 150, 104, 6); c.stroke(); for (i = 0; i < 7; i++){ c.globalAlpha = .25 + r()*.6; c.fillRect(216, 24 + i*13, 30 + r()*100, 5); }
    c.globalAlpha = .8; c.lineWidth = 3; c.beginPath(); c.arc(426, 64, 38, -1.9, .4 + r()*2.4); c.stroke(); c.globalAlpha = .3; c.lineWidth = 1.5; c.beginPath(); c.arc(426, 64, 48, 0, 7); c.stroke();
    c.globalAlpha = .9; c.font = "700 26px " + UI; c.textAlign = "center"; c.textBaseline = "middle"; c.fillText(String(40 + Math.floor(r()*59)), 426, 66); c.globalAlpha = 1; x.t.needsUpdate = true; }
  var PROP = {
    shelf:function(g, pl){ var b = new T3.Group(); b.position.set(-.78, .73, .12); g.add(b); sh(add(rbox(.46, .05, .22, .012), MAT.gun, 0, .025, 0, b)); var mats = [];
      for (var i = 0; i < 9; i++){ var up = i === 5, cm = emis(i % 3 === 0 ? "#ffd27a" : pl.c, 1.4); mats.push(cm); sh(add(rbox(.034, .2, .15, .008), MAT.black, -.176 + i*.044, .15 + (up ? .05 : 0), 0, b)); add(new T3.BoxGeometry(.012, .12, .004), cm, -.176 + i*.044, .15 + (up ? .05 : 0), .077, b); }
      return function(t, on){ mats.forEach(function(m, i){ m.color.copy(col(i % 3 === 0 ? "#ffd27a" : pl.c, on ? 1.6 + 1.8*Math.max(0, Math.sin(t*3 - i*.7)) : .7)); }); }; },
    pc:function(g, pl){ var b = new T3.Group(); b.position.set(-.82, .73, .06); g.add(b); sh(add(new T3.CylinderGeometry(.07, .09, .04, 24), MAT.gun, 0, .02, 0, b)); sh(add(new T3.CylinderGeometry(.014, .014, .2, 12), MAT.steel, 0, .14, 0, b));
      var hd = new T3.Group(); hd.position.set(0, .25, 0); b.add(hd); var P = []; for (var i = 0; i <= 10; i++){ var r = i/10*.15; P.push(V2(r, r*r*3.2)); }
      var dish = sh(add(new T3.LatheGeometry(P, 40), std({color:0xd9dde2, metalness:.9, roughness:.3, side:T3.DoubleSide}), 0, 0, 0, hd)); dish.rotation.x = 1.0; add(new T3.CylinderGeometry(.004, .004, .12, 6), MAT.steel, 0, .05, .08, hd).rotation.x = 1.0;
      var led = emis("#ff5a4a", 4); add(new T3.SphereGeometry(.011, 10, 8), led, 0, .1, .155, hd);
      return function(t, on){ hd.rotation.y = on ? t*.7 : .5; led.color.copy(col("#ff5a4a", on ? (Math.sin(t*7) > 0 ? 5 : .4) : .8)); }; },
    cab:function(g, pl){ var b = new T3.Group(); b.position.set(.76, .73, .08); g.add(b); var mats = [];
      for (var i = 0; i < 3; i++){ var open = i === 1; sh(add(rbox(.44, .07, .3, .012), MAT.gun, open ? .0 : 0, .04 + i*.085, open ? .08 : 0, b)); var m = emis(pl.c, 1.2); mats.push(m); add(new T3.BoxGeometry(.1, .012, .004), m, .12, .04 + i*.085, (open ? .08 : 0) + .152, b); add(rbox(.12, .016, .02, .006), MAT.steel, -.08, .04 + i*.085, (open ? .08 : 0) + .158, b); }
      add(new T3.PlaneGeometry(.36, .1), emis("#fff3d6", 1.1), 0, .163, .1, b).rotation.x = FLAT;
      return function(t, on){ mats.forEach(function(m, i){ m.color.copy(col(pl.c, on ? (i === 1 ? 3.4 : 1.4) : .7)); }); }; },
    bench:function(g, pl){ var b = new T3.Group(); b.position.set(.8, .73, .04); g.add(b); sh(add(new T3.CylinderGeometry(.075, .09, .05, 24), MAT.gun, 0, .025, 0, b));
      var j1 = new T3.Group(); j1.position.y = .05; b.add(j1); sh(add(rbox(.04, .24, .04, .012), MAT.ceramic, 0, .12, 0, j1)); sh(add(new T3.SphereGeometry(.032, 16, 12), MAT.steel, 0, .24, 0, j1));
      var j2 = new T3.Group(); j2.position.y = .24; j1.add(j2); sh(add(rbox(.034, .2, .034, .01), MAT.ceramic, 0, .1, 0, j2)); sh(add(new T3.SphereGeometry(.026, 16, 12), MAT.steel, 0, .2, 0, j2));
      var j3 = new T3.Group(); j3.position.y = .2; j2.add(j3); sh(add(new T3.CylinderGeometry(.012, .02, .07, 12), MAT.gun, 0, .035, 0, j3)); var tip = emis(pl.c, 4); add(new T3.SphereGeometry(.013, 10, 8), tip, 0, .078, 0, j3);
      sh(add(rbox(.1, .1, .1, .02), std({color:0x1b2230, metalness:.6, roughness:.25}), -.26, .05, .1, b)); j1.rotation.z = .5; j2.rotation.z = -1.5; j3.rotation.z = -.9;
      return function(t, on){ if (on){ j1.rotation.y = Math.sin(t*.9)*.5; j1.rotation.z = .5 + Math.sin(t*1.3)*.12; j2.rotation.z = -1.5 + Math.sin(t*1.7)*.2; } tip.color.copy(col(pl.c, on ? 4 + 3*Math.sin(t*23) : 1)); }; }
  };
  var desks = {}, deskHits = [];
  ["shelf","pc","cab","bench"].forEach(function(id, idx){
    var pl = Object.assign({}, DESKS[id]), g = new T3.Group(); desks[id] = pl; g.userData.desk = id; g.position.set(pl.pos[0], 0, pl.pos[1]); scene.add(g);
    var deskBody = sh(add(rbox(1.96, .62, .5, .05), MAT.gun, 0, .37, -.02, g)); deskBody.userData.desk = id; deskHits.push(deskBody); add(rbox(1.82, .07, .44, .02), MAT.black, 0, .035, -.02, g);
    sh(add(rbox(2.24, .055, .76, .022), MAT.trim, 0, .702, 0, g)); add(rbox(2.02, .012, .58, .004), MAT.glass, 0, .7335, 0, g);
    var ui = ctex(512, 128); deskUI(ui, pl, 31 + idx*17); var uiM = additive(new T3.MeshBasicMaterial({map:ui.t, color:col("#ffffff", .6)})); add(new T3.PlaneGeometry(1.96, .49), uiM, 0, .741, 0, g).rotation.x = FLAT;
    add(rbox(1.64, .37, .03, .012), MAT.glass, 0, .37, .224, g);
    var lt = ctex(760, 180), draw = function(){ var c = lt.ctx; c.clearRect(0, 0, 760, 180); c.fillStyle = "#000"; c.fillRect(0, 0, 760, 180); c.fillStyle = pl.c; c.fillRect(26, 30, 9, 120); c.textBaseline = "middle"; c.fillStyle = "#f2f9ff"; c.font = "700 98px " + UI; c.fillText(pl.name, 62, 78);
      c.fillStyle = pl.c; c.font = "600 36px " + UI; var x = 64; pl.en.split("").forEach(function(ch){ c.fillText(ch, x, 146); x += c.measureText(ch).width + 9; }); lt.t.needsUpdate = true; };
    LABELS.push(draw); var lm = additive(new T3.MeshBasicMaterial({map:lt.t, color:col("#ffffff", 1.25)})); add(new T3.PlaneGeometry(1.56, .37), lm, 0, .37, .2415, g);
    var edgeM = emis(pl.c, 2.4); add(new T3.BoxGeometry(2.12, .014, .014), edgeM, 0, .668, .374, g); add(new T3.BoxGeometry(1.8, .012, .012), edgeM, 0, .078, .236, g);
    [-1, 1].forEach(function(sx){ add(new T3.CylinderGeometry(.012, .012, .012, 10), MAT.steel, sx*.74, .5, .24, g).rotation.x = Math.PI/2; add(new T3.CylinderGeometry(.012, .012, .012, 10), MAT.steel, sx*.74, .22, .24, g).rotation.x = Math.PI/2; });
    [-1, 1].forEach(function(sx){ sh(add(rbox(.07, .68, .62, .02), MAT.trim, sx*1.03, .345, -.02, g)); for (var k = 0; k < 5; k++) add(new T3.BoxGeometry(.009, .2, .012), MAT.black, sx*(.86 + k*.024), .37, .232, g); });
    [EM.green, EM.amber, EM.off].forEach(function(m, k){ add(new T3.SphereGeometry(.008, 8, 6), m, -.93 + k*.035, .615, .232, g); });
    (function(){ var sx = pl.pos[0] < 0 ? 1 : -1, cv = new T3.CatmullRomCurve3([new T3.Vector3(sx*.98, .3, .2), new T3.Vector3(sx*1.12, .06, .34), new T3.Vector3(sx*1.3, .022, .7), new T3.Vector3(sx*1.22, .022, 1.25), new T3.Vector3(sx*1.5, .022, 1.7)]);
      sh(add(new T3.TubeGeometry(cv, 40, .02, 8), MAT.rubber, 0, 0, 0, g)); add(new T3.CylinderGeometry(.06, .07, .03, 16), MAT.steel, sx*1.5, .015, 1.7, g); })();
    var gp = pool(pl.c, .14, 3.4, pl.pos[0], pl.pos[1] + .6), tick = PROP[id](g, pl), on = false, bad = false;
    pl.set = function(o, b){ on = o; bad = b; uiM.color.copy(col(b ? "#ff6a5a" : "#ffffff", o ? 1.5 : .55)); edgeM.color.copy(col(b ? "#ff5a4a" : pl.c, o ? 5 : 2.2)); gp.material.color.copy(col(b ? "#ff5a4a" : pl.c, o ? .34 : .13)); };
    TICK.push(function(t){ tick(t, on); });
  });

  // ================= 窗外：行星与星空 =================
  (function(){ var n = 1400, p = new Float32Array(n*3), cc = new Float32Array(n*3), r = rng(3);
    for (var i = 0; i < n; i++){ var th = r()*Math.PI*2, y = r()*1.3 - .35, q = Math.sqrt(Math.max(0, 1 - y*y*.5)), d = 520; p[i*3] = Math.cos(th)*q*d; p[i*3 + 1] = y*d*.6 + 40; p[i*3 + 2] = -Math.abs(Math.sin(th))*q*d - 60; var b = .35 + Math.pow(r(), 5)*3, w = r(); cc[i*3] = b*(.8 + w*.3); cc[i*3 + 1] = b*.92; cc[i*3 + 2] = b*(1.1 - w*.3); }
    var g = new T3.BufferGeometry(); g.setAttribute("position", new T3.BufferAttribute(p, 3)); g.setAttribute("color", new T3.BufferAttribute(cc, 3)); var st = new T3.Points(g, new T3.PointsMaterial({size:1.5, sizeAttenuation:false, vertexColors:true, fog:false})); st.frustumCulled = false; scene.add(st);
    var sun = new T3.Vector3(.55, .5, -.25).normalize();
    var pm = new T3.ShaderMaterial({uniforms:{tN:{value:TX.noise}, uSun:{value:sun}, uT:{value:0}},
      vertexShader:"varying vec3 vN, vW; void main(){ vN = normalize(mat3(modelMatrix) * normal); vec4 w = modelMatrix * vec4(position, 1.); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }",
      fragmentShader:["uniform sampler2D tN; uniform vec3 uSun; uniform float uT; varying vec3 vN, vW;",
        "void main(){ vec3 n = normalize(vN), v = normalize(cameraPosition - vW); float ndl = dot(n, uSun), ndv = max(dot(n, v), 0.);",
        "  vec2 uv = vec2(atan(n.z, n.x) / 6.2831853 + uT * .0006, asin(clamp(n.y, -1., 1.)) / 3.1415927) * vec2(24., 12.);",
        "  float c1 = texture2D(tN, uv).r, c2 = texture2D(tN, uv * 2.7 + .37).g, c3 = texture2D(tN, uv * .35 + .11).g, c4 = texture2D(tN, uv * 7. + .7).r;",
        "  float land = smoothstep(.48, .56, c3 * .65 + c1 * .35); vec3 base = mix(vec3(.012, .06, .17), mix(vec3(.05, .11, .05), vec3(.2, .16, .1), c2), land);",
        "  float cloud = smoothstep(.5, .78, c1 * .5 + c2 * .3 + c4 * .2 + .08); base = mix(base, vec3(.85, .88, .92), cloud * .9);",
        "  float day = smoothstep(-.12, .4, ndl); vec3 c = base * day * 1.3;",
        "  float rim = pow(1. - ndv, 2.6); c = mix(c, vec3(.16, .4, 1.) * (day * .6 + .02), clamp(rim * 1.25, 0., 1.));",
        "  gl_FragColor = vec4(c, 1.); }"].join("\n")});
    var planet = add(new T3.SphereGeometry(400, 160, 80), pm, 0, -398, -152); planet.frustumCulled = false;
    var hm = additive(new T3.ShaderMaterial({uniforms:{uSun:{value:sun}}, side:T3.BackSide,
      vertexShader:"varying vec3 vN, vW; void main(){ vN = normalize(mat3(modelMatrix) * normal); vec4 w = modelMatrix * vec4(position, 1.); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }",
      fragmentShader:"uniform vec3 uSun; varying vec3 vN, vW; void main(){ vec3 n = normalize(vN), v = normalize(cameraPosition - vW); float e = pow(clamp(dot(n, v) * -5.5, 0., 1.), 2.2) ; float day = smoothstep(-.2, .5, dot(n, uSun)); gl_FragColor = vec4(vec3(.25, .55, 1.) * e * .9 * (day + .04), 1.); }"}));
    var halo = add(new T3.SphereGeometry(404, 160, 80), hm, 0, -398, -152); halo.frustumCulled = false;
    TICK.push(function(t){ pm.uniforms.uT.value = t; });
  })();

  // ================= 空气里的浮尘 =================
  (function(){ var n = 70, p = new Float32Array(n*3), s = new Float32Array(n), r = rng(21); for (var i = 0; i < n; i++){ var zz = -6.6 + r()*6; p[i*3] = (r() - .5)*18; p[i*3 + 1] = .3 + r()*2.1; p[i*3 + 2] = zz; s[i] = r(); }
    var g = new T3.BufferGeometry(); g.setAttribute("position", new T3.BufferAttribute(p, 3)); g.setAttribute("seed", new T3.BufferAttribute(s, 1));
    var m = additive(new T3.ShaderMaterial({uniforms:{uT:{value:0}, uS:{value:1}, tG:{value:TX.glow}},
      vertexShader:"attribute float seed; uniform float uT, uS; varying float vA; void main(){ vec3 p = position; float a = seed * 40.; p += vec3(sin(uT * .11 + a), sin(uT * .07 + a * 1.7) * .6, cos(uT * .09 + a * .6)) * .5; vec4 mv = modelViewMatrix * vec4(p, 1.); vA = .25 + .75 * fract(seed * 7.3); gl_PointSize = uS * (4. + 14. * fract(seed * 3.1)) / -mv.z; gl_Position = projectionMatrix * mv; }",
      fragmentShader:"uniform sampler2D tG; varying float vA; void main(){ gl_FragColor = vec4(vec3(1., .93, .82) * texture2D(tG, gl_PointCoord).r * vA * .32, 1.); }"}));
    var pts = new T3.Points(g, m); pts.frustumCulled = false; scene.add(pts); TICK.push(function(t){ m.uniforms.uT.value = env.reduce ? 0 : t; m.uniforms.uS.value = R.getPixelRatio() * env.view.clientHeight / 420; });
  })();

  // 天眼模式下地面浮出的战术网格
  var gridM = additive(new T3.ShaderMaterial({uniforms:{uK:{value:0}, uC:{value:col(CY, 1)}},
    vertexShader:"varying vec3 vW; void main(){ vec4 w = modelMatrix * vec4(position, 1.); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }",
    fragmentShader:"uniform float uK; uniform vec3 uC; varying vec3 vW; void main(){ vec2 g = abs(fract(vW.xz) - .5), fw = fwidth(vW.xz); float l = max(smoothstep(.5 - fw.x * 1.5, .5, g.x), smoothstep(.5 - fw.y * 1.5, .5, g.y)); float fade = smoothstep(11., 2., length(vW.xz - vec2(0., -5.2))); gl_FragColor = vec4(uC * l * fade * uK, 1.); }"}));
  onFloor(26, 22, gridM, 0, -2, .009);

  return { TICK: TICK, LABELS: LABELS, alertRing: alertRing, alertGlow: alertGlow, gridM: gridM, glassRefl: glassRefl, screenGlass: screenGlass, desks: desks, deskHits: deskHits, docks: docks, core: core };
}

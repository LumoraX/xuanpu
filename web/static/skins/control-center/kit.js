// 控制中心皮肤：公共工具、程序化贴图与材质（全部现算，不依赖外部图片）。
// 从第七版原型（docs/superpowers/specs/prototypes/2026-11-28-control-center-v7.html）移植。

// root：add() 不指定父节点时挂到哪（三维场景）
export function createKit(T3, R, RoundedBoxGeometry, root) {
  var UI = '"DIN Alternate","Bahnschrift","PingFang SC","HarmonyOS Sans SC","Microsoft YaHei",system-ui,sans-serif';
  var V2 = function(x, y){ return new T3.Vector2(x, y); };
  var MAXA = R.capabilities.getMaxAnisotropy();
  function col(c, k){ var x = new T3.Color(c); if (k != null) x.multiplyScalar(k); return x; }
  function add(geo, m, x, y, z, parent){ var o = new T3.Mesh(geo, m); o.position.set(x || 0, y || 0, z || 0); (parent || root).add(o); return o; }
  function sh(o, cast, recv){ o.castShadow = cast !== false; o.receiveShadow = recv !== false; return o; }
  function rbox(w, h, d, r, seg){ return new RoundedBoxGeometry(w, h, d, seg || 3, Math.min(r, w/2 - .0004, h/2 - .0004, d/2 - .0004)); }
  function ctex(w, h, srgb){ var c = document.createElement("canvas"); c.width = w; c.height = h; var t = new T3.CanvasTexture(c); if (srgb !== false) t.colorSpace = T3.SRGBColorSpace; t.anisotropy = MAXA; return {c:c, ctx:c.getContext("2d"), t:t}; }
  // 叠加发光：只加颜色，不动画面的透明度（大屏是网页元素，透明度决定它露不露出来）
  function additive(m){ m.blending = T3.CustomBlending; m.blendEquation = T3.AddEquation; m.blendSrc = T3.SrcAlphaFactor; m.blendDst = T3.OneFactor; m.blendSrcAlpha = T3.ZeroFactor; m.blendDstAlpha = T3.OneFactor; m.transparent = true; m.depthWrite = false; return m; }
  // 自发光：亮度可以超过 1，交给后期的泛光
  function emis(c, k, o){ return new T3.MeshBasicMaterial(Object.assign({color:col(c, k == null ? 1 : k), fog:false}, o || {})); }
  function rrShape(w, h, r){ var s = new T3.Shape(), x = -w/2, y = -h/2; s.moveTo(x + r, y); s.lineTo(x + w - r, y); s.absarc(x + w - r, y + r, r, -Math.PI/2, 0, false); s.lineTo(x + w, y + h - r); s.absarc(x + w - r, y + h - r, r, 0, Math.PI/2, false);
    s.lineTo(x + r, y + h); s.absarc(x + r, y + h - r, r, Math.PI/2, Math.PI, false); s.lineTo(x, y + r); s.absarc(x + r, y + r, r, Math.PI, Math.PI*1.5, false); return s; }
  function rrPath(c, x, y, w, h, r){ c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
  // 方盒子的贴图坐标按真实尺寸铺，墙板纹理才不会被拉伸（s 是一张贴图盖多少米）
  function boxUV(g, w, h, d, s){ var uv = g.attributes.uv, dims = [[d,h],[d,h],[w,d],[w,d],[w,h],[w,h]]; for (var f = 0; f < 6; f++) for (var i = 0; i < 4; i++){ var k = f*4 + i; uv.setXY(k, uv.getX(k)*dims[f][0]/s, uv.getY(k)*dims[f][1]/s); } return g; }

  // ================= 程序化贴图：表面的细微起伏、污迹、板缝，全部现算，不依赖外部图片 =================
  function rng(seed){ var a = seed >>> 0; return function(){ a |= 0; a = a + 0x6D2B79F5 | 0; var t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
  function vnoise(N, P, seed){ var r = rng(seed*977 + P), g = new Float32Array(P*P), i; for (i = 0; i < P*P; i++) g[i] = r();
    var out = new Float32Array(N*N); for (var y = 0; y < N; y++){ var fy = y/N*P, y0 = Math.floor(fy), ty = fy - y0, y1 = (y0 + 1) % P; ty = ty*ty*(3 - 2*ty);
      for (var x = 0; x < N; x++){ var fx = x/N*P, x0 = Math.floor(fx), tx = fx - x0, x1 = (x0 + 1) % P; tx = tx*tx*(3 - 2*tx);
        var a = g[y0*P + x0], b = g[y0*P + x1], c = g[y1*P + x0], d = g[y1*P + x1]; out[y*N + x] = (a + (b - a)*tx)*(1 - ty) + (c + (d - c)*tx)*ty; } }
    return out; }
  function fbm(N, P, oct, seed){ var out = new Float32Array(N*N), amp = .5, tot = 0, i; for (var o = 0; o < oct; o++){ var n = vnoise(N, P << o, seed + o*7); for (i = 0; i < N*N; i++) out[i] += n[i]*amp; tot += amp; amp *= .5; } for (i = 0; i < N*N; i++) out[i] /= tot; return out; }
  function texFrom(N, fn, srgb){ var x = ctex(N, N, srgb), im = x.ctx.createImageData(N, N), d = im.data; for (var i = 0; i < N*N; i++){ var c = fn(i); d[i*4] = c[0]; d[i*4 + 1] = c[1]; d[i*4 + 2] = c[2]; d[i*4 + 3] = 255; }
    x.ctx.putImageData(im, 0, 0); x.t.wrapS = x.t.wrapT = T3.RepeatWrapping; x.t.needsUpdate = true; return x.t; }
  function normalFrom(H, N, k){ return texFrom(N, function(i){ var x = i % N, y = (i - x)/N, l = H[y*N + (x + N - 1) % N], r = H[y*N + (x + 1) % N], u = H[((y + N - 1) % N)*N + x], d = H[((y + 1) % N)*N + x];
      var nx = (l - r)*k, ny = (d - u)*k, inv = 1/Math.sqrt(nx*nx + ny*ny + 1); return [(nx*inv*.5 + .5)*255, (ny*inv*.5 + .5)*255, (inv*.5 + .5)*255]; }, false); }
  function clamp01(v){ return v < 0 ? 0 : v > 1 ? 1 : v; }
  var TX = {};
  (function(){
    var N = 256, i, x, y, dx, dy, d, g;
    // 通用：细微橘皮起伏 + 指纹污迹（粗糙度）
    var m = fbm(N, 6, 5, 11), s = fbm(N, 3, 4, 23), f = fbm(N, 48, 2, 5);
    TX.microN = normalFrom(m, N, 3);
    TX.microR = texFrom(N, function(i){ var v = clamp01(.66 + (s[i] - .5)*.95 + (f[i] - .5)*.22)*255; return [v, v, v]; }, false);
    TX.noise = texFrom(N, function(i){ var v = m[i]*255, w = s[i]*255; return [v, w, f[i]*255]; }, false);
    // 拉丝金属
    var rr = rng(9), row = new Float32Array(N), fine = vnoise(N, 64, 31), br = new Float32Array(N*N); for (y = 0; y < N; y++) row[y] = rr(); for (i = 0; i < N*N; i++) br[i] = row[(i / N) | 0]*.75 + fine[i]*.25;
    TX.brushN = normalFrom(br, N, 1.1);
    // 地面：一张贴图 2×2 块板，带板缝、划痕、拖痕
    var F = 512, T = 256, fm = fbm(F, 8, 5, 41), fs = fbm(F, 4, 4, 57), fd = fbm(F, 64, 2, 77), r2 = rng(77), H = new Float32Array(F*F), seam = new Float32Array(F*F), tileV = [r2(), r2(), r2(), r2()];
    for (i = 0; i < F*F; i++){ x = i % F; y = (i / F) | 0; dx = Math.min(x % T, T - 1 - x % T); dy = Math.min(y % T, T - 1 - y % T); d = Math.min(dx, dy); g = d < 1.5 ? 1 : d < 4 ? (4 - d)/2.5 : 0; seam[i] = g; H[i] = fm[i]*.05 + fd[i]*.012 - g*.6; }
    var sc = ctex(F, F, false), cx = sc.ctx; cx.fillStyle = "#000"; cx.fillRect(0, 0, F, F); cx.strokeStyle = "#fff"; cx.lineCap = "round";
    for (i = 0; i < 80; i++){ cx.globalAlpha = .12 + r2()*.5; cx.lineWidth = .5 + r2()*.9; var x0 = r2()*F, y0 = r2()*F, a = r2()*6.28, L = 20 + r2()*130; cx.beginPath(); cx.moveTo(x0, y0); cx.quadraticCurveTo(x0 + Math.cos(a)*L*.5 + (r2() - .5)*24, y0 + Math.sin(a)*L*.5 + (r2() - .5)*24, x0 + Math.cos(a)*L, y0 + Math.sin(a)*L); cx.stroke(); }
    var scd = cx.getImageData(0, 0, F, F).data;
    TX.floorN = normalFrom(H, F, 5);
    TX.floorA = texFrom(F, function(i){ var x = i % F, y = (i / F) | 0, tv = tileV[(x < T ? 0 : 1) + (y < T ? 0 : 2)], v = 82 + (tv - .5)*10 + (fm[i] - .5)*9 + scd[i*4]/255*12 - seam[i]*26; return [v*.9, v*.97, v*1.1]; }, true);
    TX.floorR = texFrom(F, function(i){ var v = clamp01(.17 + (fs[i] - .5)*.3 + (fd[i] - .5)*.07 + scd[i*4]/255*.3 + seam[i]*.6); v = Math.max(.05, v)*255; return [v, v, 0]; }, false);
    // 舱壁：一米见方的错缝面板，带铆钉、边缘磨损
    var hm = fbm(F, 8, 5, 91), hs = fbm(F, 3, 4, 13), HH = new Float32Array(F*F), hseam = new Float32Array(F*F), hedge = new Float32Array(F*F);
    for (i = 0; i < F*F; i++){ x = i % F; y = (i / F) | 0; var xx = x % T, yy = y; dx = Math.min(xx, T - 1 - xx); dy = Math.min(yy, F - 1 - yy); d = Math.min(dx, dy);
      g = d < 1.5 ? 1 : d < 3.5 ? (3.5 - d)/2 : 0; var e = d >= 3.5 && d < 9 ? 1 - (d - 3.5)/5.5 : 0, rx = dx - 16, ry = dy - 16, rv = Math.sqrt(rx*rx + ry*ry), rivet = Math.max(0, 1 - rv/4.5);
      hseam[i] = g; hedge[i] = e; HH[i] = hm[i]*.04 - g*.7 + Math.min(1, rivet*1.6)*.35; }
    TX.hullN = normalFrom(HH, F, 3);
    TX.hullA = texFrom(F, function(i){ var v = 112 + (hm[i] - .5)*16 + (hs[i] - .5)*18 + hedge[i]*10 - hseam[i]*34; return [v*.9, v*.97, v*1.1]; }, true);
    TX.hullR = texFrom(F, function(i){ var v = clamp01(.5 + (hs[i] - .5)*.36 + (hm[i] - .5)*.12 - hedge[i]*.1 + hseam[i]*.4); v = Math.max(.2, v)*255; return [v, v, 0]; }, false);
    // 柔光点、软阴影
    var gl = ctex(128, 128), c = gl.ctx, gr = c.createRadialGradient(64, 64, 0, 64, 64, 64); gr.addColorStop(0, "rgba(255,255,255,1)"); gr.addColorStop(.2, "rgba(255,255,255,.55)"); gr.addColorStop(.5, "rgba(255,255,255,.14)"); gr.addColorStop(1, "rgba(255,255,255,0)"); c.fillStyle = gr; c.fillRect(0, 0, 128, 128); TX.glow = gl.t;
    var sd = ctex(128, 128), c2 = sd.ctx, g2 = c2.createRadialGradient(64, 64, 0, 64, 64, 64); g2.addColorStop(0, "rgba(0,0,0,.9)"); g2.addColorStop(.45, "rgba(0,0,0,.5)"); g2.addColorStop(1, "rgba(0,0,0,0)"); c2.fillStyle = g2; c2.fillRect(0, 0, 128, 128); TX.blob = sd.t;
  })();

  // ================= 材质 =================
  function std(o){ return new T3.MeshStandardMaterial(o); }
  function phy(o){ return new T3.MeshPhysicalMaterial(o); }
  function rep(t, x, y){ var c = t.clone(); c.repeat.set(x, y); c.needsUpdate = true; return c; }
  var MAT = {
    hull: std({map:TX.hullA, normalMap:TX.hullN, normalScale:V2(1.1, 1.1), roughnessMap:TX.hullR, roughness:1, metalness:.55}),
    hullD: std({map:TX.hullA, color:0x8a8f98, normalMap:TX.hullN, normalScale:V2(1.1, 1.1), roughnessMap:TX.hullR, roughness:1, metalness:.55}),
    trim: std({color:0x5c6470, metalness:.92, roughness:.42, roughnessMap:rep(TX.microR, 2, 2), normalMap:rep(TX.brushN, 3, 3), normalScale:V2(.22, .22)}),
    gun: std({color:0x39404a, metalness:.85, roughness:.44, roughnessMap:rep(TX.microR, 2, 2), normalMap:rep(TX.microN, 4, 4), normalScale:V2(.12, .12)}),
    steel: std({color:0xc3c8ce, metalness:1, roughness:.3, roughnessMap:rep(TX.microR, 2, 2), normalMap:rep(TX.brushN, 4, 4), normalScale:V2(.3, .3)}),
    black: std({color:0x090a0d, metalness:.05, roughness:.78, roughnessMap:TX.microR}),
    rubber: std({color:0x0d0e11, metalness:0, roughness:.9}),
    glass: phy({color:0x010203, metalness:0, roughness:.045, clearcoat:1, clearcoatRoughness:.02, roughnessMap:rep(TX.microR, 1, 1), envMapIntensity:1.5}),
    ceramic: phy({color:0xc6cad0, metalness:0, roughness:.34, clearcoat:1, clearcoatRoughness:.05, roughnessMap:rep(TX.microR, 1.5, 1.5), normalMap:rep(TX.microN, 3, 3), normalScale:V2(.045, .045)}),
    ivory: phy({color:0xd2c6ae, metalness:0, roughness:.34, clearcoat:1, clearcoatRoughness:.05, roughnessMap:rep(TX.microR, 1.5, 1.5), normalMap:rep(TX.microN, 3, 3), normalScale:V2(.045, .045)}),
    gold: std({color:0xe2b25c, metalness:1, roughness:.26, roughnessMap:rep(TX.microR, 2, 2)})
  };
  var CY = "#58dcff", WARM = "#ffb877";
  var EM = {cy:emis(CY, 2.6), cyLo:emis(CY, 1.3), warm:emis(WARM, 3.2), warmLo:emis(WARM, 1.6), white:emis("#eaf2ff", 2.4), green:emis("#6dffa8", 3), red:emis("#ff5a4a", 3.4), amber:emis("#ffb454", 3), off:emis("#1a222c", 1)};

  return { T3, R, UI, V2, col, add, sh, rbox, ctex, additive, emis, rrShape, rrPath, boxUV, rng, clamp01, TX, std, phy, rep, MAT, CY, WARM, EM, FLAT: -Math.PI / 2 };
}

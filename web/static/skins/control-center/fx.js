// 控制中心皮肤：后期管线（高动态范围 → 地面倒影 → 环境光遮蔽 → 泛光 → 景深 → 调色输出）。
// 画面的透明度一路保留：大屏是垫在画布下面的网页元素，画布在那里是「洞」，光晕、暗角、反光叠在洞上。
// env.quality：0 关掉遮蔽与景深，1 关掉景深，2 全开

export function createFX(kit, scene, camera, env) {
  var T3 = kit.T3, R = kit.R, V2 = kit.V2, TX = kit.TX;

    var tri = new T3.BufferGeometry(); tri.setAttribute("position", new T3.Float32BufferAttribute([-1,-1,0, 3,-1,0, -1,3,0], 3)); tri.setAttribute("uv", new T3.Float32BufferAttribute([0,0, 2,0, 0,2], 2));
    var quad = new T3.Mesh(tri, null), ocam = new T3.OrthographicCamera(-1, 1, 1, -1, 0, 1); quad.frustumCulled = false;
    var VS = "varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }";
    function mat(fs, u, o){ return new T3.ShaderMaterial(Object.assign({vertexShader:VS, fragmentShader:fs, uniforms:u, depthTest:false, depthWrite:false, blending:T3.NoBlending, toneMapped:false}, o || {})); }
    function draw(m, target){ quad.material = m; R.setRenderTarget(target || null); R.render(quad, ocam); }
    function u(v){ return {value:v}; }
    var LZ = "uniform float uNear, uFar; float lz(float d){ return uNear * uFar / (uFar - d * (uFar - uNear)); }\n";
    var IGN = "float ign(vec2 p){ return fract(52.9829189 * fract(dot(p, vec2(.06711056, .00583715)))); }\n";
    var COC = "uniform float uFocus, uRange, uAp; float cocz(float z){ return clamp((abs(z - uFocus) - uRange) / z * uAp, 0., 1.) * mix(1., .4, smoothstep(50., 160., z)); }\n";
    var NF = {uNear:u(.3), uFar:u(700)}, DOFU = {uFocus:u(14), uRange:u(4), uAp:u(.9)};

    // —— 环境光遮蔽：只用深度，法线从深度还原
    var mAO = mat(IGN + [
      "uniform sampler2D tDepth; uniform mat4 uPI; uniform vec2 uTexel; uniform float uP11, uAspect, uRad, uInt; varying vec2 vUv;",
      "vec3 vp(vec2 uv){ float d = texture2D(tDepth, uv).x; vec4 v = uPI * vec4(uv * 2. - 1., d * 2. - 1., 1.); return v.xyz / v.w; }",
      "void main(){",
      "  float d0 = texture2D(tDepth, vUv).x; if (d0 > .99999){ gl_FragColor = vec4(1.); return; }",
      "  vec3 p = vp(vUv), xa = vp(vUv + vec2(uTexel.x, 0.)) - p, xb = p - vp(vUv - vec2(uTexel.x, 0.)), ya = vp(vUv + vec2(0., uTexel.y)) - p, yb = p - vp(vUv - vec2(0., uTexel.y));",
      "  vec3 n = normalize(cross(abs(xa.z) < abs(xb.z) ? xa : xb, abs(ya.z) < abs(yb.z) ? ya : yb));",
      "  float ry = min(uRad * uP11 * .5 / -p.z, .12), a0 = ign(gl_FragCoord.xy) * 6.2831853, occ = 0.;",
      "  for (int i = 0; i < 18; i++){",
      "    float f = (float(i) + .5) / 18., a = a0 + float(i) * 2.39996323; vec2 o = vec2(cos(a) / uAspect, sin(a)) * (sqrt(f) * ry);",
      "    vec3 v = vp(vUv + o) - p; float vv = dot(v, v);",
      "    occ += max(0., dot(v, n) - .004 * -p.z - .012) / (vv + .003) * step(vv, uRad * uRad * 3.);",
      "  }",
      "  gl_FragColor = vec4(vec3(clamp(1. - occ * uInt * uRad / 18., 0., 1.)), 1.);",
      "}"].join("\n"), {tDepth:u(null), uPI:u(new T3.Matrix4()), uTexel:u(V2(1, 1)), uP11:u(1), uAspect:u(1), uRad:u(.5), uInt:u(.85)});
    var mAOB = mat(LZ + [
      "uniform sampler2D tAO, tDepth; uniform vec2 uDir; varying vec2 vUv;",
      "void main(){ float z0 = lz(texture2D(tDepth, vUv).x), s = 0., w = 0.;",
      "  for (int i = -4; i <= 4; i++){ vec2 uv = vUv + uDir * float(i); float z = lz(texture2D(tDepth, uv).x), k = exp(-float(i * i) / 9.) * max(0., 1. - abs(z - z0) / (z0 * .025 + .02)); s += texture2D(tAO, uv).r * k; w += k; }",
      "  gl_FragColor = vec4(vec3(s / max(w, 1e-4)), 1.); }"].join("\n"), Object.assign({tAO:u(null), tDepth:u(null), uDir:u(V2(0, 0))}, NF));

    // —— 泛光：逐级缩小再逐级放大叠回去，亮处自然晕开
    var DOWN = [
      "uniform sampler2D tSrc; uniform vec2 uTexel; uniform float uThr; varying vec2 vUv;",
      "vec3 S(float x, float y){ return min(texture2D(tSrc, vUv + vec2(x, y) * uTexel).rgb, vec3(48.)); }",
      "void main(){ vec3 a = S(-2., 2.), b = S(0., 2.), c = S(2., 2.), d = S(-2., 0.), e = S(0., 0.), f = S(2., 0.), g = S(-2., -2.), h = S(0., -2.), i = S(2., -2.), j = S(-1., 1.), k = S(1., 1.), l = S(-1., -1.), m = S(1., -1.);",
      "  vec3 o = e * .125 + (a + c + g + i) * .03125 + (b + d + f + h) * .0625 + (j + k + l + m) * .125;",
      "#ifdef FIRST",
      "  float br = max(o.r, max(o.g, o.b)), kn = uThr * .5, so = clamp(br - uThr + kn, 0., 2. * kn); so = so * so / (4. * kn + 1e-4); o *= max(so, br - uThr) / max(br, 1e-4);",
      "#endif",
      "  gl_FragColor = vec4(o, 1.); }"].join("\n");
    var mPre = mat(DOWN, {tSrc:u(null), uTexel:u(V2(1, 1)), uThr:u(1)}, {defines:{FIRST:1}}), mDown = mat(DOWN, {tSrc:u(null), uTexel:u(V2(1, 1)), uThr:u(1)});
    var UPS = [
      "uniform sampler2D tSrc; uniform vec2 uTexel; varying vec2 vUv;",
      "void main(){ vec2 d = uTexel; vec3 c = texture2D(tSrc, vUv).rgb * 4.;",
      "  c += (texture2D(tSrc, vUv + vec2(d.x, 0.)).rgb + texture2D(tSrc, vUv - vec2(d.x, 0.)).rgb + texture2D(tSrc, vUv + vec2(0., d.y)).rgb + texture2D(tSrc, vUv - vec2(0., d.y)).rgb) * 2.;",
      "  c += texture2D(tSrc, vUv + d).rgb + texture2D(tSrc, vUv - d).rgb + texture2D(tSrc, vUv + vec2(d.x, -d.y)).rgb + texture2D(tSrc, vUv + vec2(-d.x, d.y)).rgb;",
      "  gl_FragColor = vec4(c / 16., 1.); }"].join("\n");
    var mUp = mat(UPS, {tSrc:u(null), uTexel:u(V2(1, 1))}, {blending:T3.CustomBlending, blendEquation:T3.AddEquation, blendSrc:T3.OneFactor, blendDst:T3.OneFactor});
    var mTent = mat(UPS.replace("vec3 c = texture2D(tSrc, vUv).rgb * 4.", "vec4 c = texture2D(tSrc, vUv) * 4.").replace(/\.rgb/g, "").replace("vec4(c / 16., 1.)", "c / 16."), {tSrc:u(null), uTexel:u(V2(1, 1))});

    // —— 景深：焦外的像素按弥散圆收集周围的颜色
    var mDof = mat(LZ + COC + IGN + [
      "uniform sampler2D tSrc, tDepth; uniform vec2 uTexel; uniform float uMaxR; varying vec2 vUv;",
      "float coc(vec2 uv){ return cocz(lz(texture2D(tDepth, uv).x)); }",
      "void main(){ float c0 = coc(vUv); vec4 acc = texture2D(tSrc, vUv); float w = 1.;",
      "  if (c0 > .03){ float a0 = ign(gl_FragCoord.xy) * 6.2831853;",
      "    for (int i = 0; i < 36; i++){ float f = (float(i) + .5) / 36., a = a0 + float(i) * 2.39996323; vec2 uv = vUv + vec2(cos(a), sin(a)) * (sqrt(f) * c0 * uMaxR) * uTexel;",
      "      float k = clamp(coc(uv) / c0 * 1.6, 0., 1.); acc += texture2D(tSrc, uv) * k; w += k; } }",
      "  gl_FragColor = acc / w; }"].join("\n"), Object.assign({tSrc:u(null), tDepth:u(null), uTexel:u(V2(1, 1)), uMaxR:u(14)}, NF, DOFU));

    // —— 输出：合成、电影色调映射、调色、暗角、颗粒
    var mOut = mat(LZ + COC + [
      "uniform sampler2D tScene, tDepth, tAO, tBloom, tDof; uniform float uT, uExp, uBloom, uAO, uVig, uGrain, uCA, uDof, uSat; uniform vec3 uTint; varying vec2 vUv;",
      "vec3 fit(vec3 v){ vec3 a = v * (v + .0245786) - .000090537, b = v * (.983729 * v + .4329510) + .238081; return a / b; }",
      "vec3 aces(vec3 c){ c = mat3(.59719, .07600, .02840, .35458, .90834, .13383, .04823, .01566, .83777) * (c / .6); c = fit(c); return clamp(mat3(1.60475, -.10208, -.00327, -.53108, 1.10813, -.07276, -.07367, -.00605, 1.07602) * c, 0., 1.); }",
      "vec4 scn(vec2 uv){ vec4 s = texture2D(tScene, uv); if (uDof > .5){ float c = cocz(lz(texture2D(tDepth, uv).x)); s = mix(s, texture2D(tDof, uv), smoothstep(.03, .3, c)); } return s; }",
      "void main(){",
      "  vec2 q = vUv - .5; float r2 = dot(q, q); vec4 s = scn(vUv); vec3 c = s.rgb; float a = clamp(s.a, 0., 1.);",
      "  if (uCA > 0.){ vec2 o = q * r2 * uCA; c.r = scn(vUv + o).r; c.b = scn(vUv - o).b; }",
      "  float ao = mix(1., texture2D(tAO, vUv).r, uAO); c *= mix(ao, 1., clamp(max(c.r, max(c.g, c.b)) - 1., 0., 1.));",
      "  c += texture2D(tBloom, vUv).rgb * uBloom;",
      "  c = aces(c * uExp);",
      "  float l = dot(c, vec3(.2126, .7152, .0722)); c = mix(vec3(l), c, uSat) * uTint;",
      "  c *= mix(vec3(.93, 1., 1.08), vec3(1.05, 1., .94), smoothstep(.04, .75, l));",   // 暗部偏青蓝、亮部偏暖
      "  c = mix(c, c * c * (3. - 2. * c), .18) + vec3(.004, .005, .008);",                                           // 轻微提对比
      "  float v = smoothstep(.1, .62, r2) * uVig; c *= 1. - v; a = 1. - (1. - a) * (1. - v * .9);",
      "  c = mix(c * 12.92, 1.055 * pow(max(c, vec3(1e-5)), vec3(1. / 2.4)) - .055, step(vec3(.0031308), c));",
      "  float n = fract(sin(dot(gl_FragCoord.xy + fract(uT) * 211., vec2(12.9898, 78.233))) * 43758.5453) - .5; c += n * uGrain * (1.15 - l);",
      "  gl_FragColor = vec4(max(c, 0.), a);",
      "}"].join("\n"), Object.assign({tScene:u(null), tDepth:u(null), tAO:u(null), tBloom:u(null), tDof:u(null), uT:u(0), uExp:u(1), uBloom:u(.12), uAO:u(1), uVig:u(.7), uGrain:u(.035), uCA:u(.005), uDof:u(0), uSat:u(1.06), uTint:u(new T3.Vector3(1, 1, 1))}, NF, DOFU));

    var W = 0, H = 0, T = {}, white = new T3.DataTexture(new Uint8Array([255, 255, 255, 255]), 1, 1); white.needsUpdate = true;
    function rt(w, h, o){ return new T3.WebGLRenderTarget(Math.max(2, w | 0), Math.max(2, h | 0), Object.assign({type:T3.HalfFloatType, depthBuffer:false, stencilBuffer:false, generateMipmaps:false}, o || {})); }
    function build(w, h){
      if (w === W && h === H && T.scene) return; W = w; H = h;
      Object.keys(T).forEach(function(k){ [].concat(T[k]).forEach(function(x){ x.dispose(); }); });
      T.scene = rt(w, h, {depthBuffer:true, depthTexture:new T3.DepthTexture(w, h, T3.UnsignedIntType), samples: env.quality >= 1 ? 4 : 0});
      T.refl = rt(w/2, h/2, {depthBuffer:true, generateMipmaps:true, minFilter:T3.LinearMipmapLinearFilter});
      T.ao = rt(w/2, h/2, {type:T3.UnsignedByteType}); T.ao2 = rt(w/2, h/2, {type:T3.UnsignedByteType}); T.dof = rt(w/2, h/2); T.dof2 = rt(w/2, h/2);
      T.bloom = []; var bw = w/2, bh = h/2; for (var i = 0; i < 6; i++){ T.bloom.push(rt(bw, bh)); bw /= 2; bh /= 2; }
    }
    // —— 地面倒影：把镜头翻到地面下面再拍一遍
    var vcam = new T3.PerspectiveCamera(), rp = new T3.Plane(), up = new T3.Vector3(0, 1, 0), cp = new T3.Vector4(), qv = new T3.Vector4(), reflM = new T3.Matrix4(); vcam.layers.enable(1);
    function reflect(look){
      vcam.position.set(camera.position.x, -camera.position.y, camera.position.z); vcam.up.set(0, -1, 0); vcam.lookAt(look.x, -look.y, look.z);
      vcam.updateMatrixWorld(); vcam.matrixWorldInverse.copy(vcam.matrixWorld).invert(); vcam.projectionMatrix.copy(camera.projectionMatrix);
      reflM.set(.5, 0, 0, .5, 0, .5, 0, .5, 0, 0, .5, .5, 0, 0, 0, 1).multiply(vcam.projectionMatrix).multiply(vcam.matrixWorldInverse);
      rp.set(up, 0).applyMatrix4(vcam.matrixWorldInverse); cp.set(rp.normal.x, rp.normal.y, rp.normal.z, rp.constant);
      var pm = vcam.projectionMatrix.elements; qv.set((Math.sign(cp.x) + pm[8]) / pm[0], (Math.sign(cp.y) + pm[9]) / pm[5], -1, (1 + pm[10]) / pm[14]);
      cp.multiplyScalar(2 / cp.dot(qv)); pm[2] = cp.x; pm[6] = cp.y; pm[10] = cp.z + 1 - .003; pm[14] = cp.w;
      api.reflHide.forEach(function(o){ o.visible = false; }); R.setRenderTarget(T.refl); R.render(scene, vcam); api.reflHide.forEach(function(o){ o.visible = true; });
    }
    function tex(m, k, t){ m.uniforms[k].value = t; }
    function render(t, look){
      var P = api.P, useAO = env.quality >= 1, useDof = env.quality >= 2 && P.ap > .01, B = T.bloom, i;
      R.shadowMap.needsUpdate = true; reflect(look);
      api.floorU.tRefl.value = T.refl.texture; api.floorU.uReflM.value.copy(reflM);
      R.setRenderTarget(T.scene); R.render(scene, camera);
      var sc = T.scene.texture, dp = T.scene.depthTexture; NF.uNear.value = camera.near; NF.uFar.value = camera.far; DOFU.uFocus.value = P.focus; DOFU.uRange.value = P.range; DOFU.uAp.value = P.ap;
      if (useAO){ tex(mAO, "tDepth", dp); mAO.uniforms.uPI.value.copy(camera.projectionMatrixInverse); mAO.uniforms.uTexel.value.set(1/W, 1/H); mAO.uniforms.uP11.value = camera.projectionMatrix.elements[5]; mAO.uniforms.uAspect.value = W/H; draw(mAO, T.ao);
        tex(mAOB, "tDepth", dp); tex(mAOB, "tAO", T.ao.texture); mAOB.uniforms.uDir.value.set(2/W, 0); draw(mAOB, T.ao2); tex(mAOB, "tAO", T.ao2.texture); mAOB.uniforms.uDir.value.set(0, 2/H); draw(mAOB, T.ao); }
      tex(mPre, "tSrc", sc); mPre.uniforms.uTexel.value.set(1/W, 1/H); draw(mPre, B[0]);
      // 大屏的内容不在三维画面里，把它的亮度单独补进泛光
      api.glowU.tScene.value = sc; api.glowU.uRes.value.set(B[0].width, B[0].height); R.autoClear = false; camera.layers.set(2); R.setRenderTarget(B[0]); R.render(scene, camera); camera.layers.set(0);
      R.autoClear = true; for (i = 1; i < B.length; i++){ tex(mDown, "tSrc", B[i - 1].texture); mDown.uniforms.uTexel.value.set(1/B[i - 1].width, 1/B[i - 1].height); draw(mDown, B[i]); }
      R.autoClear = false; for (i = B.length - 1; i > 0; i--){ tex(mUp, "tSrc", B[i].texture); mUp.uniforms.uTexel.value.set(1/B[i].width, 1/B[i].height); draw(mUp, B[i - 1]); } R.autoClear = true;
      if (useDof){ tex(mDof, "tSrc", sc); tex(mDof, "tDepth", dp); mDof.uniforms.uTexel.value.set(1/W, 1/H); mDof.uniforms.uMaxR.value = P.maxR * R.getPixelRatio(); draw(mDof, T.dof); tex(mTent, "tSrc", T.dof.texture); mTent.uniforms.uTexel.value.set(2.4/W, 2.4/H); draw(mTent, T.dof2); }
      var o = mOut.uniforms; o.tScene.value = sc; o.tDepth.value = dp; o.tAO.value = useAO ? T.ao.texture : white; o.tBloom.value = B[0].texture; o.tDof.value = T.dof2.texture; o.uDof.value = useDof ? 1 : 0;
      o.uT.value = t; o.uExp.value = P.exp; o.uSat.value = P.sat; o.uBloom.value = P.bloom; o.uTint.value.set(P.tint[0], P.tint[1], P.tint[2]);
      draw(mOut, null);
    }
    var api = {build:build, render:render, reflHide:[], floorU:{tRefl:u(null), uReflM:u(new T3.Matrix4()), uReflK:u(1), tSm:u(TX.microR)}, glowU:{tScene:u(null), uRes:u(V2(1, 1))},
      P:{focus:14, range:4, ap:.9, maxR:13, exp:1.2, sat:1.06, bloom:.12, tint:[1, 1, 1]}, out:mOut};
    return api;
}

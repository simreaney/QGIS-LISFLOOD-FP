/*
 * The flow animation's 3D view: terrain, water, and particle trails, in WebGL 2.
 *
 * Water levels and the terrain live in textures with one texel per cell, and every
 * vertex looks its own height up. So the height stretch and the moment between two
 * keyframes are just numbers, and nothing is rebuilt as the flood moves. Trails are the
 * particles' last positions, in one texture layer per point in time. Each is drawn at
 * the level of the water now, so it stays on the surface from every camera angle.
 */
(function (root) {
  'use strict';
  const Core = root.FlowCore;
  const FOV = 32 * Math.PI / 180;
  const SUN = [-0.55, 0.62, -0.56];                 // east, up, south
  const LIFT = 0.1;                                 // the picture sits this much above the middle
  const TRAIL_POINTS = 48;
  const TRAIL_STEP = 1 / 24;                        // s of watching time between points
  const ACROSS = 128;                               // particles per row of a trail layer

  const COMMON = `#version 300 es
  precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DArray;
  uniform ivec2 uSize; uniform vec2 uCell; uniform vec2 uRise; uniform mat4 uCamera;
  uniform sampler2D uGround, uA, uB, uPhase; uniform float uMix;
  ivec2 inside(ivec2 c) { return clamp(c, ivec2(0), uSize - 1); }
  vec4 water(ivec2 c) {
    c = inside(c);
    vec2 p = texelFetch(uPhase, c, 0).xy;
    float w = clamp((uMix - p.x) / max(p.y - p.x, 1e-4), 0.0, 1.0);
    return mix(texelFetch(uA, c, 0), texelFetch(uB, c, 0), w);
  }
  vec3 place(vec2 g, float level) {
    return vec3((g.x - 0.5 * float(uSize.x - 1)) * uCell.x, (level - uRise.x) * uRise.y,
                (g.y - 0.5 * float(uSize.y - 1)) * uCell.y);
  }`;

  const GROUND_VS = COMMON + `
  out vec2 vGrid; out float vLevel; out vec3 vNormal; out vec2 vLight;
  void main() {
    ivec2 c = ivec2(gl_VertexID % uSize.x, gl_VertexID / uSize.x);
    vec4 here = texelFetch(uGround, c, 0);
    float e = texelFetch(uGround, inside(c + ivec2(1, 0)), 0).r, w = texelFetch(uGround, inside(c - ivec2(1, 0)), 0).r;
    float s = texelFetch(uGround, inside(c + ivec2(0, 1)), 0).r, n = texelFetch(uGround, inside(c - ivec2(0, 1)), 0).r;
    vNormal = normalize(vec3((w - e) * uRise.y / (2.0 * uCell.x), 1.0, (n - s) * uRise.y / (2.0 * uCell.y)));
    vGrid = vec2(c); vLevel = here.r; vLight = here.gb;
    gl_Position = uCamera * vec4(place(vGrid, here.r), 1.0);
  }`;

  const GROUND_FS = COMMON + `
  in vec2 vGrid; in float vLevel; in vec3 vNormal; in vec2 vLight; out vec4 colour;
  uniform vec3 uSun; uniform float uImage, uContour, uTop; uniform sampler2D uPicture;
  vec3 relief(float t) {
    vec3 a = vec3(.20, .245, .175), b = vec3(.30, .325, .215), c = vec3(.40, .365, .27), d = vec3(.52, .49, .425), e = vec3(.72, .71, .68);
    return t < .12 ? mix(a, b, t / .12) : t < .4 ? mix(b, c, (t - .12) / .28) : t < .75 ? mix(c, d, (t - .4) / .35) : mix(d, e, (t - .75) / .25);
  }
  void main() {
    vec3 base = relief(clamp((vLevel - uRise.x) / max(uTop - uRise.x, .01), 0.0, 1.0));
    if (uImage > .5) base = pow(texture(uPicture, (vGrid + .5) / vec2(uSize)).rgb, vec3(1.7)) * 1.05;
    vec3 n = normalize(vNormal);
    float sun = max(dot(n, uSun), 0.0) * mix(.25, 1.0, vLight.y);
    vec3 lit = base * (vec3(.34, .40, .48) * (.6 + .4 * n.y) * vLight.x + vec3(1.10, 1.03, .92) * sun);
    if (uContour > 0.0) {
      float v = vLevel / uContour, w = fwidth(v);
      float line = 1.0 - smoothstep(0.0, 1.3, abs(fract(v - .5) - .5) / max(w, 1e-5));
      lit *= 1.0 - .34 * line * (1.0 - smoothstep(.25, .6, w));
    }
    colour = vec4(pow(lit, vec3(1.0 / 1.7)), 1.0);
  }`;

  // cut edges of the block: from the ground down to a base, or the water down to the ground
  const WALL_VS = COMMON + `
  layout(location = 0) in uint aCorner;
  uniform float uBase, uIsWater;
  out float vUp; out vec2 vGrid; out float vDepth;
  void main() {
    int c = int(aCorner >> 1u); bool low = (aCorner & 1u) == 1u;
    ivec2 at = ivec2(c % uSize.x, c / uSize.x);
    float ground = texelFetch(uGround, at, 0).r; vec4 w = water(at);
    float level = uIsWater > .5 ? (low ? ground : max(w.x, ground)) : (low ? uBase : ground);
    vUp = low ? 0.0 : 1.0; vGrid = vec2(at); vDepth = w.y;
    gl_Position = uCamera * vec4(place(vGrid, level), 1.0);
  }`;
  const WALL_FS = COMMON + `
  in float vUp; in vec2 vGrid; in float vDepth; out vec4 colour; uniform float uIsWater, uDraw; uniform vec3 uEarth;
  void main() {
    if (uIsWater > .5) {
      float a = .86 * smoothstep(.5 * uDraw, uDraw, vDepth);
      if (a < .01) discard;
      colour = vec4(mix(vec3(.05, .20, .32), vec3(.16, .43, .56), vUp) * a, a);
    } else colour = vec4(uEarth * mix(.55, 1.0, vUp), 1.0);
  }`;

  const WATER_VS = COMMON + `
  out vec2 vGrid; out vec4 vWater; out float vBed; out vec3 vNormal;
  void main() {
    ivec2 c = ivec2(gl_VertexID % uSize.x, gl_VertexID / uSize.x);
    vec4 w = water(c);
    vec4 e = water(c + ivec2(1, 0)), k = water(c - ivec2(1, 0)), s = water(c + ivec2(0, 1)), n = water(c - ivec2(0, 1));
    // slope from wet neighbours only: a dry one carries the ground, not the surface
    float ge = e.y > 0.0 ? e.x : w.x, gk = k.y > 0.0 ? k.x : w.x, gs = s.y > 0.0 ? s.x : w.x, gn = n.y > 0.0 ? n.x : w.x;
    vNormal = normalize(vec3((gk - ge) * uRise.y / (2.0 * uCell.x), 1.0, (gn - gs) * uRise.y / (2.0 * uCell.y)));
    vGrid = vec2(c); vWater = w; vBed = texelFetch(uGround, c, 0).r;
    gl_Position = uCamera * vec4(place(vGrid, w.x), 1.0);
    gl_Position.z -= 1e-4 * gl_Position.w;
  }`;
  const WATER_FS = COMMON + `
  in vec2 vGrid; in vec4 vWater; in float vBed; in vec3 vNormal; out vec4 colour;
  uniform vec3 uSun, uEye; uniform sampler2D uNoise, uRamp; uniform vec2 uMetres;
  uniform float uDraw, uTime, uDrift, uRipple, uMode, uRampTop, uClear, uTypical;
  vec2 ripple(vec2 m, vec2 move, float size) {
    // two copies carried by the flow, each reset while the other covers for it
    float p = fract(uTime / 1.4), q = fract(p + .5);
    vec2 a = texture(uNoise, (m - move * (p - .5)) / size).rg - .5;
    vec2 b = texture(uNoise, (m - move * (q - .5)) / size + .37).rg - .5;
    return mix(a, b, abs(2.0 * p - 1.0));
  }
  void main() {
    float depth = min(vWater.x - vBed, vWater.y * 3.0);
    float cover = smoothstep(.3 * uDraw, 1.1 * uDraw, vWater.y) * smoothstep(0.0, .4 * uDraw, vWater.x - vBed);
    if (cover < .01) discard;
    float speed = length(vWater.zw), pace = clamp(speed / uTypical, 0.0, 1.6);
    vec2 m = vGrid * uMetres, move = vWater.zw * uDrift * 1.4;
    float scale = log2(uRipple), step0 = floor(scale), part = scale - step0;
    vec2 r = mix(ripple(m, move, exp2(step0)), ripple(m, move, exp2(step0 + 1.0)), part);
    vec3 n = normalize(vNormal + vec3(r.x, 0.0, r.y) * (.10 + .55 * pace));
    vec3 look = normalize(uEye - place(vGrid, vWater.x));
    float glance = pow(1.0 - max(dot(n, look), 0.0), 4.0);
    float glint = pow(max(dot(n, normalize(uSun + look)), 0.0), 130.0);
    float thick = 1.0 - exp(-max(depth, 0.0) / uClear);
    vec3 tint; float solid;
    if (uMode < .5) {
      tint = mix(vec3(.17, .49, .66), vec3(.02, .15, .33), thick);
      solid = mix(.72, .96, thick);
    } else {
      float v = uMode < 1.5 ? vWater.y : speed;
      tint = texture(uRamp, vec2(clamp(v / uRampTop, 0.0, 1.0), .5)).rgb;
      solid = .93;
    }
    float day = .72 + .34 * max(dot(n, uSun), 0.0);
    float shiny = uMode < .5 ? 1.0 : .35;           // keep the legend's colours readable
    vec3 c = tint * day + vec3(.55, .70, .80) * glance * .55 * shiny + vec3(1.0, .96, .86) * glint * .55 * shiny;
    c += vec3(.75, .88, .92) * smoothstep(.25, .5, length(r)) * smoothstep(.8, 1.6, pace) * .25 * shiny;
    float a = clamp(solid + glance * .3, 0.0, 1.0) * cover;
    colour = vec4(min(c, 1.0) * a, a);
  }`;

  const DRIFT = `
  uniform sampler2DArray uTrail; uniform int uHead, uLayers, uAcross;
  vec4 point(int i, int back) {
    return texelFetch(uTrail, ivec3(i % uAcross, i / uAcross, (uHead - back + uLayers) % uLayers), 0);
  }
  float surface(vec2 g) {
    vec2 b = clamp(floor(g), vec2(0.0), vec2(uSize - 2)), f = clamp(g - b, 0.0, 1.0); ivec2 c = ivec2(b);
    return mix(mix(water(c).x, water(c + ivec2(1, 0)).x, f.x), mix(water(c + ivec2(0, 1)).x, water(c + ivec2(1, 1)).x, f.x), f.y);
  }
  // 1 where the water is a pale colour of its key, so a white particle would not show
  uniform vec2 uPaleBelow;
  float pale(vec4 at) {
    if (uPaleBelow.x > 0.0) return 1.0 - smoothstep(.7, 1.3, water(ivec2(at.xy + .5)).y / uPaleBelow.x);
    return uPaleBelow.y > 0.0 ? 1.0 - smoothstep(.8, 1.2, at.z / uPaleBelow.y) : 0.0;
  }
  vec4 onScreen(vec2 g) { vec4 p = uCamera * vec4(place(g, surface(g)), 1.0); p.z -= 9e-4 * p.w; return p; }`;

  const TRAIL_VS = COMMON + DRIFT + `
  uniform vec2 uPixels; uniform float uWidth; uniform int uPoints;
  out float vAlong; out float vAlpha; out float vSpeed; out vec3 vEdge; out float vPale;
  void main() {
    int k = gl_VertexID >> 1; float side = (gl_VertexID & 1) == 0 ? -1.0 : 1.0;
    vec4 head = point(gl_InstanceID, 0);
    int age = int(floor(head.w)); vAlpha = fract(head.w); vPale = 0.0; vEdge = vec3(0.0);
    vAlong = float(k) / float(uPoints - 1);
    if (age < 1 || vAlpha <= 0.0) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); vSpeed = 0.0; return; }
    int at = min(k, age), before = max(at - 1, 0), after = at == 0 ? 1 : at;
    vec4 here = point(gl_InstanceID, at); vSpeed = here.z;
    vec4 p = onScreen(here.xy);
    vec4 a = before == at ? p : onScreen(point(gl_InstanceID, before).xy);
    vec4 b = after == at ? p : onScreen(point(gl_InstanceID, after).xy);
    vec2 dir = (a.xy / a.w - b.xy / b.w) * uPixels; float len = length(dir);
    vec2 across = len > 1e-4 ? vec2(-dir.y, dir.x) / len : vec2(0.0);
    // never narrower than a pixel, or it breaks into dashes: a finer line is fainter instead
    float wish = uWidth * (1.0 - .75 * vAlong), wide = max(wish, .5) + 1.0;
    vEdge = vec3(side * wide, wide, min(wish / .5, 1.0)); vPale = pale(here);
    p.xy += across * side * wide / uPixels * p.w;
    gl_Position = p;
  }`;
  const TRAIL_FS = COMMON + `
  in float vAlong; in float vAlpha; in float vSpeed; in vec3 vEdge; in float vPale; out vec4 colour;
  uniform vec3 uTrailColour, uTrailDark; uniform float uBySpeed, uRampTop2, uStrength; uniform sampler2D uSpeedRamp;
  void main() {
    float a = vAlpha * pow(1.0 - vAlong, 1.25) * clamp(vEdge.y - .5 - abs(vEdge.x), 0.0, 1.0) * vEdge.z * uStrength;
    vec3 c = uBySpeed > .5 ? texture(uSpeedRamp, vec2(clamp(vSpeed / uRampTop2, 0.0, 1.0), .5)).rgb : mix(uTrailColour, uTrailDark, vPale);
    colour = vec4(c * a, a);
  }`;
  const DOT_VS = COMMON + DRIFT + `
  uniform float uDot, uNear; out float vAlpha; out float vSpeed; out float vPale;
  void main() {
    vec4 head = point(gl_VertexID, 0); vAlpha = fract(head.w); vSpeed = head.z; vPale = pale(head);
    if (vAlpha <= 0.0) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; }
    gl_Position = onScreen(head.xy);
    gl_PointSize = uDot * clamp(uNear / gl_Position.w, .6, 1.8);
  }`;
  const DOT_FS = COMMON + `
  in float vAlpha; in float vSpeed; in float vPale; out vec4 colour;
  uniform vec3 uTrailColour, uTrailDark; uniform float uBySpeed, uRampTop2; uniform sampler2D uSpeedRamp;
  void main() {
    float r = length(gl_PointCoord - .5) * 2.0;
    float a = vAlpha * (1.0 - smoothstep(.55, 1.0, r));
    if (a < .01) discard;
    vec3 c = uBySpeed > .5 ? mix(texture(uSpeedRamp, vec2(clamp(vSpeed / uRampTop2, 0.0, 1.0), .5)).rgb, vec3(1.0), .35) : mix(uTrailColour, uTrailDark, vPale);
    colour = vec4(c * a, a);
  }`;

  function hex(text) {
    const v = parseInt(text.slice(1), 16);
    return [(v >> 16) / 255, ((v >> 8) & 255) / 255, (v & 255) / 255];
  }

  /** Colours between [value, '#rrggbb'] stops, as `n` RGBA bytes from 0 to `top`. */
  function rampBytes(stops, top, n) {
    const out = new Uint8Array(n * 4);
    for (let i = 0; i < n; i++) {
      const v = i / (n - 1) * top;
      let k = 0;
      while (k < stops.length - 2 && stops[k + 1][0] < v) k++;
      const a = stops[k], b = stops[Math.min(k + 1, stops.length - 1)];
      const f = Math.min(Math.max((v - a[0]) / Math.max(b[0] - a[0], 1e-9), 0), 1);
      const p = hex(a[1]), q = hex(b[1]);
      for (let c = 0; c < 3; c++) out[i * 4 + c] = Math.round(255 * (p[c] + (q[c] - p[c]) * f));
      out[i * 4 + 3] = 255;
    }
    return out;
  }

  class View {
    constructor(canvas, flood, options) {
      this.canvas = canvas;
      this.flood = flood;
      const gl = this.gl = canvas.getContext('webgl2', { alpha: true, antialias: true, premultipliedAlpha: true,
                                                         powerPreference: 'high-performance' });
      if (!gl) throw new Error('This animation needs WebGL 2, which this browser or its graphics driver does not offer.');
      this.options = Object.assign({
        particles: 6144, density: 1, trail: 1, mode: 'natural', trailBySpeed: false, contours: 0, image: true,
        rise: Core.stretch(flood), trailColour: '#f4fbff', earth: '#4a4238',
      }, options);
      const across = Math.max(flood.W * flood.dx, flood.H * flood.dy);
      this.unit = 2 / across;                       // metres to world units
      this.across = across;
      this.time = 0;                                // watching time, for the ripples
      this.camera = { yaw: -0.42, pitch: 0.66, distance: 4, at: [0, 0, 0] };
      this.programs = {};
      const add = (name, vs, fs) => { this.programs[name] = this.program(vs, fs); };
      add('ground', GROUND_VS, GROUND_FS); add('wall', WALL_VS, WALL_FS); add('water', WATER_VS, WATER_FS);
      add('trail', TRAIL_VS, TRAIL_FS); add('dot', DOT_VS, DOT_FS);
      this.empty = gl.createVertexArray();
      this.textures = new Map();
      this.phases = new Map();
      this.buildMesh();
      this.buildNoise();
      this.ground = this.texture(gl.NEAREST);
      this.setRise(this.options.rise);
      this.ramp = this.texture(gl.LINEAR);
      this.speedRamp = this.texture(gl.LINEAR);
      this.trailRamp = this.texture(gl.LINEAR);
      this.picture = null;
      this.setParticles(this.options.particles);
      this.home();
    }

    // -- set-up -----------------------------------------------------------------
    program(vs, fs) {
      const gl = this.gl, p = gl.createProgram();
      for (const [kind, text] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
        const s = gl.createShader(kind);
        gl.shaderSource(s, text);
        gl.compileShader(s);
        gl.attachShader(p, s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) {
          throw new Error('The graphics driver rejected the drawing code: ' + gl.getShaderInfoLog(s));
        }
      }
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) {
        throw new Error('The graphics driver rejected the drawing code: ' + gl.getProgramInfoLog(p));
      }
      const at = {};
      for (let i = 0, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i < n; i++) {
        const u = gl.getActiveUniform(p, i);
        at[u.name] = [gl.getUniformLocation(p, u.name), u.type];
      }
      return { p, at };
    }

    /** Set uniforms by name; ones the compiler dropped are skipped. */
    use(name, values) {
      const gl = this.gl, { p, at } = this.programs[name];
      gl.useProgram(p);
      let unit = 0;
      const all = Object.assign({}, this.shared, values);
      for (const key of Object.keys(at)) {
        const v = all[key], [where, type] = at[key];
        if (v === undefined || v === null) throw new Error('No value for ' + key);
        if (type === gl.SAMPLER_2D || type === gl.SAMPLER_2D_ARRAY) {
          gl.activeTexture(gl.TEXTURE0 + unit);
          gl.bindTexture(type === gl.SAMPLER_2D ? gl.TEXTURE_2D : gl.TEXTURE_2D_ARRAY, v);
          gl.uniform1i(where, unit++);
        } else if (type === gl.FLOAT) gl.uniform1f(where, v);
        else if (type === gl.INT) gl.uniform1i(where, v);
        else if (type === gl.FLOAT_VEC2) gl.uniform2fv(where, v);
        else if (type === gl.FLOAT_VEC3) gl.uniform3fv(where, v);
        else if (type === gl.INT_VEC2) gl.uniform2iv(where, v);
        else if (type === gl.FLOAT_MAT4) gl.uniformMatrix4fv(where, false, v);
      }
    }

    texture(filter, wrap) {
      const gl = this.gl, t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter === gl.LINEAR_MIPMAP_LINEAR ? gl.LINEAR : filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap || gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap || gl.CLAMP_TO_EDGE);
      return t;
    }

    fill(texture, inner, format, values) {
      const gl = this.gl, { W, H } = this.flood;
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
      gl.texImage2D(gl.TEXTURE_2D, 0, inner, W, H, 0, format, gl.FLOAT, values);
      return texture;
    }

    buildMesh() {
      const gl = this.gl, { top, wall } = Core.mesh(this.flood);
      if (!top.length) throw new Error('There is no terrain to draw.');
      this.topVao = gl.createVertexArray();
      gl.bindVertexArray(this.topVao);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, top, gl.STATIC_DRAW);
      this.topCount = top.length;
      this.wallVao = gl.createVertexArray();
      gl.bindVertexArray(this.wallVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, wall, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribIPointer(0, 1, gl.UNSIGNED_INT, 0, 0);
      this.wallCount = wall.length;
      gl.bindVertexArray(null);
    }

    /** Slopes of a repeating random surface, for the ripples. */
    buildNoise() {
      const gl = this.gl, N = 256, rnd = Core.random(7), height = new Float32Array(N * N);
      for (const [cells, weight] of [[8, 1], [16, 0.6], [32, 0.36], [64, 0.2]]) {
        const v = Array.from({ length: cells * cells }, rnd), size = N / cells;
        for (let y = 0; y < N; y++) {
          for (let x = 0; x < N; x++) {
            const i = Math.floor(x / size), j = Math.floor(y / size);
            let a = x / size - i, b = y / size - j;
            a = a * a * (3 - 2 * a); b = b * b * (3 - 2 * b);
            const at = (p, q) => v[(q % cells) * cells + (p % cells)];
            height[y * N + x] += weight * ((1 - b) * ((1 - a) * at(i, j) + a * at(i + 1, j)) +
                                           b * ((1 - a) * at(i, j + 1) + a * at(i + 1, j + 1)));
          }
        }
      }
      const out = new Uint8Array(N * N * 4), at = (x, y) => height[((y + N) % N) * N + ((x + N) % N)];
      for (let y = 0; y < N; y++) {
        for (let x = 0; x < N; x++) {
          const o = (y * N + x) * 4, byte = (s) => Math.min(Math.max(Math.round(127.5 + s * 900), 0), 255);
          out[o] = byte(at(x - 1, y) - at(x + 1, y));
          out[o + 1] = byte(at(x, y - 1) - at(x, y + 1));
          out[o + 3] = 255;
        }
      }
      this.noise = this.texture(gl.LINEAR_MIPMAP_LINEAR, gl.REPEAT);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, N, N, 0, gl.RGBA, gl.UNSIGNED_BYTE, out);
      gl.generateMipmap(gl.TEXTURE_2D);
    }

    /** Stretch heights by `rise`, and work out the light to match. */
    setRise(rise) {
      const { flood, gl } = this, n = flood.size;
      this.options.rise = rise;
      this.up = this.unit * rise;
      const light = Core.light(flood, rise / Math.min(flood.dx, flood.dy), [SUN[0], SUN[2], SUN[1]]);
      const values = new Float32Array(n * 4);
      for (let i = 0; i < n; i++) {
        values[i * 4] = flood.bed[i];
        values[i * 4 + 1] = light[i * 2];
        values[i * 4 + 2] = light[i * 2 + 1];
      }
      this.fill(this.ground, gl.RGBA32F, gl.RGBA, values);
    }

    setRamps(depth, depthTop, speed, trail, speedTop) {
      const gl = this.gl;
      this.depthTop = depthTop;
      this.speedTop = speedTop;
      const load = (t, bytes) => {
        gl.bindTexture(gl.TEXTURE_2D, t);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
      };
      load(this.ramp, rampBytes(depth, depthTop, 256));
      load(this.speedRamp, rampBytes(speed, speedTop, 256));
      load(this.trailRamp, rampBytes(trail, speedTop, 256));
    }

    setPicture(image) {
      const gl = this.gl, most = gl.getParameter(gl.MAX_TEXTURE_SIZE);
      let source = image;
      if (Math.max(image.width, image.height) > most) {
        const f = most / Math.max(image.width, image.height);
        source = document.createElement('canvas');
        source.width = Math.floor(image.width * f);
        source.height = Math.floor(image.height * f);
        source.getContext('2d').drawImage(image, 0, 0, source.width, source.height);
      }
      this.picture = this.texture(gl.LINEAR_MIPMAP_LINEAR);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, source);
      gl.generateMipmap(gl.TEXTURE_2D);
      const sharp = gl.getExtension('EXT_texture_filter_anisotropic');
      if (sharp) gl.texParameterf(gl.TEXTURE_2D, sharp.TEXTURE_MAX_ANISOTROPY_EXT, 8);
    }

    setParticles(count) {
      const gl = this.gl;
      this.rows = Math.ceil(count / ACROSS);
      this.count = this.rows * ACROSS;
      this.options.particles = this.count;
      if (this.particles) this.particles.resize(this.count);
      else this.particles = new Core.Particles(this.flood, this.count, 20);
      this.points = new Float32Array(this.count * 4);
      if (this.trail) gl.deleteTexture(this.trail);
      this.trail = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.trail);
      gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA32F, ACROSS, this.rows, TRAIL_POINTS + 1);
      for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST],
                            [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) {
        gl.texParameteri(gl.TEXTURE_2D_ARRAY, k, v);
      }
      this.head = 0;
      this.sinceMark = 0;
    }

    // -- camera -----------------------------------------------------------------
    /** Aim at the middle of the block, from far enough to see all of it. */
    home(yaw, pitch) {
      const c = this.camera, { flood } = this;
      c.yaw = yaw === undefined ? -0.42 : yaw;
      c.pitch = pitch === undefined ? 0.66 : pitch;
      const x = flood.W * flood.dx * this.unit / 2, z = flood.H * flood.dy * this.unit / 2;
      const y = (flood.high - flood.low) * this.up;
      c.at = [0, y * 0.25, 0];
      let far = 1;
      for (let pass = 0; pass < 24; pass++) {
        c.distance = far;
        this.aim();
        let worst = 0;
        for (const p of [[-x, 0, -z], [x, 0, -z], [-x, 0, z], [x, 0, z], [-x, y, -z], [x, y, -z], [-x, y, z], [x, y, z]]) {
          const q = this.project3(p);
          worst = q[2] <= 0 ? 9 : Math.max(worst, Math.abs(q[0]) / 0.93, q[1] / 0.9, -q[1] / 0.7);
        }
        if (worst <= 1) break;
        far *= Math.min(Math.max(worst, 1.03), 1.5);
      }
    }

    aim() {
      const c = this.camera, cp = Math.cos(c.pitch), sp = Math.sin(c.pitch);
      this.aspect = this.canvas.width / Math.max(this.canvas.height, 1);
      this.eye = [c.at[0] + c.distance * Math.sin(c.yaw) * cp, c.at[1] + c.distance * sp,
                  c.at[2] + c.distance * Math.cos(c.yaw) * cp];
      // straight down has no 'up' of its own: use the way the camera faces
      const up = cp < 0.02 ? [-Math.sin(c.yaw), 0, -Math.cos(c.yaw)] : [0, 1, 0];
      this.sight = Core.lookAt(this.eye, c.at, up);
      const lens = Core.perspective(FOV, this.aspect, Math.max(c.distance * 0.03, 0.002), c.distance + 5);
      lens[9] = -LIFT;
      this.matrix = Core.multiply(lens, this.sight);
    }

    /** Metres the view is wide, at the point the camera turns about. */
    width() {
      return 2 * this.camera.distance * Math.tan(FOV / 2) * this.aspect / this.unit;
    }

    project3(p) {
      const m = this.matrix, w = m[3] * p[0] + m[7] * p[1] + m[11] * p[2] + m[15];
      return [(m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12]) / w,
              (m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13]) / w, w];
    }

    world(x, y, level) {
      const { flood, unit } = this;
      return [(x - (flood.W - 1) / 2) * flood.dx * unit, (level - flood.low) * this.up,
              (y - (flood.H - 1) / 2) * flood.dy * unit];
    }

    /** A ray through the screen at (sx, sy), each -1..1. */
    ray(sx, sy) {
      const s = this.sight, t = Math.tan(FOV / 2), a = sx * t * this.aspect, b = (sy - LIFT) * t;
      const d = [0, 1, 2].map((k) => s[k * 4] * a + s[k * 4 + 1] * b - s[k * 4 + 2]);
      const l = Math.hypot(d[0], d[1], d[2]);
      return d.map((v) => v / l);
    }

    /** The cell position under the screen point, on the water or the ground, or null. */
    pick(sx, sy, moment) {
      const { flood, unit, eye } = this, dir = this.ray(sx, sy);
      const { W, H } = flood, cx = flood.dx * unit, cy = flood.dy * unit;
      const height = (x, y) => {
        const g = flood.ground(x, y), s = moment.sample(x, y);
        return (s[1] >= flood.meta.min_depth ? Math.max(g, s[0]) : g);
      };
      const at = (t) => [(eye[0] + dir[0] * t) / cx + (W - 1) / 2, (eye[2] + dir[2] * t) / cy + (H - 1) / 2,
                         (eye[1] + dir[1] * t) / this.up + flood.low];
      if (dir[1] >= 0 && eye[1] > (flood.high - flood.low) * this.up) return null;
      const ceiling = (flood.high - flood.low) * this.up;
      let t = eye[1] > ceiling ? (ceiling - eye[1]) / dir[1] : 0;
      const step = Math.min(cx, cy) * 0.6;
      for (let n = 0; n < 6000; n++, t += step) {
        const p = at(t);
        if (p[2] < flood.low - 1) return null;
        if (p[0] < 0 || p[1] < 0 || p[0] > W - 1 || p[1] > H - 1) continue;
        if (p[2] <= height(p[0], p[1])) {
          let lo = t - step, hi = t;
          for (let k = 0; k < 8; k++) {
            const m = (lo + hi) / 2, q = at(m);
            if (q[2] <= height(q[0], q[1])) hi = m; else lo = m;
          }
          const q = at(hi), x = Math.min(Math.max(q[0], 0), W - 1), y = Math.min(Math.max(q[1], 0), H - 1);
          return flood.valid[Math.round(y) * W + Math.round(x)] ? { x, y } : null;
        }
      }
      return null;
    }

    // -- drawing ----------------------------------------------------------------
    keyframe(k) {
      const gl = this.gl;
      let t = this.textures.get(k);
      if (t) { this.textures.delete(k); this.textures.set(k, t); return t; }   // now the newest
      if (this.textures.size >= 5) {
        const old = this.textures.keys().next().value;
        gl.deleteTexture(this.textures.get(old));
        this.textures.delete(old);
      }
      t = this.fill(this.texture(gl.NEAREST), gl.RGBA32F, gl.RGBA, this.flood.frame(k));
      this.textures.set(k, t);
      return t;
    }

    phase(k) {
      const gl = this.gl;
      let t = this.phases.get(k);
      if (t) return t;
      if (this.phases.size >= 3) {
        const old = this.phases.keys().next().value;
        gl.deleteTexture(this.phases.get(old));
        this.phases.delete(old);
      }
      t = this.fill(this.texture(gl.NEAREST), gl.RG32F, gl.RG, this.flood.phases(k));
      this.phases.set(k, t);
      return t;
    }

    /** Get the next pair of keyframes ready before they are needed. */
    prepare(k) {
      if (k < 0 || k + 1 >= this.flood.frames) return;
      this.keyframe(k + 1);
      this.phase(k);
    }

    /** Move the particles on: `flow` s of model time in `dt` s of watching. */
    drift(moment, flow, dt) {
      const gl = this.gl, p = this.particles;
      const seen = (x, y) => {
        const q = this.project3(this.world(x, y, this.flood.ground(x, y)));
        return q[2] > 0 && Math.abs(q[0]) < 1.12 && Math.abs(q[1]) < 1.12;
      };
      p.active = this.wanted(moment);
      // stop at every trail point on the way, so a slow frame leaves no gaps in the trails
      for (let left = dt; left > 1e-6;) {
        const part = Math.min(TRAIL_STEP - this.sinceMark, left);
        p.step(moment, flow * part / dt, part, seen);
        this.storePoints();
        left -= part;
        this.sinceMark += part;
        if (this.sinceMark < TRAIL_STEP - 1e-6) break;
        this.sinceMark = 0;
        this.head = (this.head + 1) % (TRAIL_POINTS + 1);
        p.mark(TRAIL_POINTS);
        this.storePoints();
      }
      gl.bindTexture(gl.TEXTURE_2D_ARRAY, null);
    }

    /** How many particles suit the water in view, so it looks as full from any distance. */
    wanted(moment) {
      const { flood, camera } = this, wet = moment.wetCells(), n = Math.min(wet.length, 200);
      if (!n) return 0;
      let seen = 0;
      for (let i = 0; i < n; i++) {
        const c = wet[Math.floor((i + 0.5) / n * wet.length)], x = c % flood.W, y = (c / flood.W) | 0;
        if (moment.sample(x, y)[1] < flood.meta.min_depth) continue;
        const q = this.project3(this.world(x, y, flood.bed[c]));
        if (q[2] > 0 && Math.abs(q[0]) < 1.1 && Math.abs(q[1]) < 1.1) seen += (camera.distance / q[2]) ** 2;
      }
      // the water's share of a screen 1000 units high
      const size = 1000 / (2 * camera.distance * Math.tan(FOV / 2));
      const cell = flood.dx * flood.dy * (this.unit * size) ** 2 * Math.max(Math.sin(camera.pitch), 0.25);
      return Math.min(Math.round(seen / n * wet.length * cell / 210 * this.options.density), this.count);
    }

    storePoints() {
      const gl = this.gl;
      gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.trail);
      gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, this.head, ACROSS, this.rows, 1, gl.RGBA, gl.FLOAT,
                       this.particles.write(this.points));
    }

    draw(moment, driftRate) {
      const gl = this.gl, { flood, options: o, canvas } = this, meta = flood.meta;
      this.aim();
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      const l = Math.hypot(SUN[0], SUN[1], SUN[2]), sun = SUN.map((v) => v / l);
      const picture = o.image && this.picture;
      const base = flood.low - 0.05 / this.up;
      this.shared = {
        uSize: [flood.W, flood.H], uCell: [flood.dx * this.unit, flood.dy * this.unit],
        uRise: [flood.low, this.up], uCamera: this.matrix, uGround: this.ground,
        uA: this.keyframe(moment.k), uB: this.keyframe(moment.k + 1), uPhase: this.phase(moment.k),
        uMix: moment.f, uSun: sun, uDraw: meta.min_depth,
      };

      gl.disable(gl.BLEND);
      gl.depthMask(true);
      this.use('ground', { uImage: picture ? 1 : 0, uPicture: this.picture || this.noise, uContour: o.contours, uTop: flood.high });
      gl.bindVertexArray(this.topVao);
      gl.drawElements(gl.TRIANGLES, this.topCount, gl.UNSIGNED_INT, 0);
      const wall = { uBase: base, uIsWater: 0, uEarth: hex(o.earth) };
      this.use('wall', wall);
      gl.bindVertexArray(this.wallVao);
      gl.drawArrays(gl.TRIANGLES, 0, this.wallCount);

      // the water leaves no depth behind, so only the ground can hide a trail
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
      this.use('water', {
        uEye: this.eye, uNoise: this.noise, uRamp: o.mode === 'speed' ? this.speedRamp : this.ramp,
        uMetres: [flood.dx, flood.dy], uTime: this.time, uDrift: driftRate, uRipple: this.width() / 9,
        uMode: o.mode === 'depth' ? 1 : o.mode === 'speed' ? 2 : 0,
        uRampTop: o.mode === 'speed' ? this.speedTop : this.depthTop,
        uClear: Math.max(meta.dmax * 0.28, 0.25), uTypical: meta.typical_speed,
      });
      gl.bindVertexArray(this.topVao);
      gl.drawElements(gl.TRIANGLES, this.topCount, gl.UNSIGNED_INT, 0);
      this.use('wall', Object.assign(wall, { uIsWater: 1 }));
      gl.bindVertexArray(this.wallVao);
      gl.drawArrays(gl.TRIANGLES, 0, this.wallCount);

      gl.bindVertexArray(this.empty);
      const ratio = canvas.height / 900 * 1.0, points = Math.max(Math.round(TRAIL_POINTS * o.trail), 2);
      const trail = {
        uTrail: this.trail, uHead: this.head, uLayers: TRAIL_POINTS + 1, uAcross: ACROSS,
        uPixels: [canvas.width / 2, canvas.height / 2], uWidth: Math.max(1.05 * ratio, 0.8), uPoints: points,
        uTrailColour: hex(o.trailColour), uTrailDark: [0.03, 0.09, 0.17],
        uPaleBelow: [o.mode === 'depth' ? 0.4 : 0, o.mode === 'speed' ? this.speedTop * 0.42 : 0], uBySpeed: o.trailBySpeed ? 1 : 0, uRampTop2: this.speedTop,
        uSpeedRamp: this.trailRamp, uStrength: 0.8, uDot: Math.max(4.4 * ratio, 3.2), uNear: this.camera.distance,
      };
      if (o.trail > 0) {
        this.use('trail', trail);
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, points * 2, this.particles.active);
      }
      this.use('dot', trail);
      gl.drawArrays(gl.POINTS, 0, this.particles.active);
      gl.bindVertexArray(null);
      gl.depthMask(true);
    }
  }

  root.FlowView = { View, rampBytes, hex };
}(self));

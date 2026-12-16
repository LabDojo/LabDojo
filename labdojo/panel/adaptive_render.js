import {
  AdditiveBlending, Color, DepthTexture, HalfFloatType, Mesh, NearestFilter, NoBlending,
  OrthographicCamera, PlaneGeometry, Scene, ShaderMaterial, Vector2, WebGLRenderTarget,
} from "three";

// A finite burst after input settles. Only the renderer is sampled, never the
// playback clock, controls, physics or the pose update callbacks.
const SETTLE_MS = 220;
const PIXEL_BUDGET = 2400000;
const OFFSETS = [
  [1, -3], [-1, 3], [5, 1], [-5, -1], [3, 7], [-3, -7], [7, -5], [-7, 5],
];

const vertexShader = `
  varying vec2 uvScreen;
  void main() {
    uvScreen = uv;
    gl_Position = vec4(position.xy, 0., 1.);
  }`;

// Jitter the occlusion kernel as well as the projection. Reconstruct positions
// with the actual inverse projection so inset and shifted cameras stay aligned.
const sampleShader = `
  varying vec2 uvScreen;
  uniform sampler2D colorMap, depthMap;
  uniform mat4 inverseProjection;
  uniform vec2 texel;
  uniform float phase, focal;
  vec3 pointAt(vec2 uv) {
    float z = texture2D(depthMap, uv).x;
    vec4 p = inverseProjection * vec4(vec3(uv, z) * 2. - 1., 1.);
    return p.xyz / p.w;
  }
  void main() {
    vec2 uv = uvScreen;
    vec4 c = texture2D(colorMap, uv);
    if (texture2D(depthMap, uv).x < 1.) {
      vec3 p = pointAt(uv);
      vec3 dx = pointAt(uv + vec2(texel.x, 0.)) - p;
      vec3 dy = pointAt(uv + vec2(0., texel.y)) - p;
      vec3 left = p - pointAt(uv - vec2(texel.x, 0.));
      vec3 down = p - pointAt(uv - vec2(0., texel.y));
      vec3 n = normalize(cross(abs(dx.z) < abs(left.z) ? dx : left,
                               abs(dy.z) < abs(down.z) ? dy : down));
      float radius = clamp(.21 * focal / max(.001, -p.z), 6., 132.);
      float noise = fract(52.982 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715))));
      float angle = 6.283185 * (noise + phase);
      vec2 dir = vec2(cos(angle), sin(angle));
      float occ = 0.;
      for (int i = 0; i < 10; ++i) {
        float t = (float(i) + fract(noise + phase)) * .1;
        vec3 delta = pointAt(uv + texel * floor(dir * (1.6 + radius * t * t) + .5)) - p;
        float d = length(delta);
        occ += max(0., dot(n, delta) / max(.0005, d) - .062) * (1. - smoothstep(.016, .24, d));
        dir = mat2(-.73737, .67549, -.67549, -.73737) * dir;
      }
      c.rgb *= max(.4, 1. - .15 * occ);
    }
    gl_FragColor = c;
  }`;

const resolveShader = `
  varying vec2 uvScreen;
  uniform sampler2D history;
  uniform float weight;
  uniform vec3 backdrop;
  uniform bool solid;
  void main() {
    vec4 c = texture2D(history, uvScreen) * weight;
    gl_FragColor = vec4(c.rgb / max(.0001, c.a), c.a);
    #include <tonemapping_fragment>
    // Three clears a solid background without applying the scene tone curve.
    if (solid) gl_FragColor = vec4(mix(backdrop, gl_FragColor.rgb, c.a), 1.);
    #include <colorspace_fragment>
    gl_FragColor.rgb *= gl_FragColor.a;
  }`;

function makePasses() {
  const screen = new Scene();
  const lens = new OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const props = { vertexShader, depthTest: false, depthWrite: false };
  const sample = new ShaderMaterial({
    ...props, fragmentShader: sampleShader, transparent: true,
    blending: AdditiveBlending, premultipliedAlpha: true, toneMapped: false,
    uniforms: {
      colorMap: { value: null }, depthMap: { value: null }, texel: { value: new Vector2() },
      inverseProjection: { value: null }, phase: { value: 0 }, focal: { value: 0 },
    },
  });
  const resolve = new ShaderMaterial({
    ...props, fragmentShader: resolveShader, blending: NoBlending,
    uniforms: {
      history: { value: null }, weight: { value: 1 },
      backdrop: { value: new Color() }, solid: { value: false },
    },
  });
  const quad = new Mesh(new PlaneGeometry(2, 2), sample);
  screen.add(quad);
  const options = { type: HalfFloatType, minFilter: NearestFilter, magFilter: NearestFilter };
  const frame = new WebGLRenderTarget(1, 1, { ...options, depthTexture: new DepthTexture(1, 1) });
  const sum = new WebGLRenderTarget(1, 1, { ...options, depthBuffer: false });

  function draw(renderer, scene, camera, index) {
    const { width, height } = renderer.domElement;
    frame.setSize(width, height);
    sum.setSize(width, height);
    const oldClear = renderer.autoClear;
    const solid = scene.background?.isColor ? scene.background : null;
    const oldColor = solid && renderer.getClearColor(new Color());
    const oldAlpha = solid && renderer.getClearAlpha();
    const oldTarget = renderer.getRenderTarget();
    const projection = camera.projectionMatrix.clone();
    const inverse = camera.projectionMatrixInverse.clone();
    try {
      const [x, y] = OFFSETS[index];
      camera.projectionMatrix.elements[8] += x / (8 * width);
      camera.projectionMatrix.elements[9] += y / (8 * height);
      camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
      resolve.uniforms.solid.value = Boolean(solid);
      if (solid) {
        resolve.uniforms.backdrop.value.copy(solid);
        scene.background = null;
        renderer.setClearColor(0, 0);
      }
      renderer.setRenderTarget(frame);
      renderer.render(scene, camera);
      const u = sample.uniforms;
      u.texel.value.set(1 / width, 1 / height);
      u.focal.value = height * projection.elements[5] / 2;
      u.phase.value = index * .618033989;
      u.inverseProjection.value = camera.projectionMatrixInverse;
      u.colorMap.value = frame.texture;
      u.depthMap.value = frame.depthTexture;
      quad.material = sample;
      // Overwrite on the first sample, including alpha, irrespective of the
      // stage clear colour. Subsequent samples add premultiplied linear RGBA.
      sample.blending = index ? AdditiveBlending : NoBlending;
      renderer.autoClear = false;
      renderer.setRenderTarget(sum);
      renderer.render(screen, lens);
      quad.material = resolve;
      resolve.uniforms.history.value = sum.texture;
      resolve.uniforms.weight.value = 1 / (index + 1);
      renderer.setRenderTarget(null);
      renderer.render(screen, lens);
    } finally {
      camera.projectionMatrix.copy(projection);
      camera.projectionMatrixInverse.copy(inverse);
      if (solid) {
        scene.background = solid;
        renderer.setClearColor(oldColor, oldAlpha);
      }
      renderer.autoClear = oldClear;
      renderer.setRenderTarget(oldTarget);
    }
  }
  function release() {
    frame.dispose();
    sum.dispose();
  }
  function dispose() {
    release();
    sample.dispose();
    resolve.dispose();
    quad.geometry.dispose();
  }
  return { draw, release, dispose };
}

export function createAdaptiveRender(renderer, scene, camera, controls) {
  const canvas = renderer.domElement;
  const doc = canvas?.ownerDocument;
  if (!doc || !renderer.isWebGLRenderer || !camera.isPerspectiveCamera) {
    return { render: () => renderer.render(scene, camera), cancel() {}, dispose() {} };
  }
  const size = new Vector2();
  let passes, timer, raf, count = 0, dragging = false, disposed = false;
  let enabled = renderer.extensions.has("EXT_color_buffer_float");
  let moving = false, active = false;
  function status(mode) {
    if (canvas.dataset.renderQuality !== mode) canvas.dataset.renderQuality = mode;
    if (canvas.dataset.renderSamples !== String(count)) canvas.dataset.renderSamples = String(count);
  }
  function interrupt() {
    if (timer != null) clearTimeout(timer);
    if (raf != null) {
      cancelAnimationFrame(raf);
      passes?.release();
    }
    raf = timer = null;
    count = 0;
  }
  function visible() {
    return !doc.hidden && canvas.clientWidth > 0 && canvas.clientHeight > 0 && !renderer.getContext().isContextLost();
  }
  function setRatio(limit) {
    renderer.getSize(size);
    const ratio = Math.min(limit, renderer.capabilities.maxTextureSize / Math.max(size.x, size.y, 1),
      Math.sqrt(PIXEL_BUDGET / Math.max(1, size.x * size.y)));
    if (renderer.getPixelRatio() !== ratio) renderer.setPixelRatio(ratio);
  }
  function refine() {
    if (disposed || !active || moving || dragging || !visible()) {
      interrupt();
      return;
    }
    try {
      if (!count) setRatio(2);
      passes ??= makePasses();
      passes.draw(renderer, scene, camera, count++);
      if (count < OFFSETS.length) {
        status("sampling");
        raf = requestAnimationFrame(refine);
      } else {
        raf = null;
        passes.release();
        status("still");
      }
    } catch (error) {
      enabled = false;
      console.warn("Static refinement unavailable", error);
      render(false);
    }
  }
  function render(inMotion = false) {
    if (disposed) return;
    active = true;
    moving = inMotion;
    interrupt();
    if (!visible()) { status("hidden"); return; }
    const interactive = moving || dragging;
    setRatio(interactive || enabled ? 1 : Math.min(devicePixelRatio || 1, 2));
    renderer.render(scene, camera);
    status(interactive ? "interactive" : "ready");
    if (!interactive && enabled) {
      timer = setTimeout(() => {
        timer = null;
        raf = requestAnimationFrame(refine);
      }, SETTLE_MS);
    }
  }
  function cancel() {
    active = false;
    interrupt();
    status("idle");
  }
  function start() {
    dragging = true;
    if (active && !moving) {
      interrupt();
      status("interactive");
    }
  }
  function end() {
    dragging = false;
    if (active && !moving) render(false);
  }
  function suspend() {
    dragging = false;
    interrupt();
    status("hidden");
  }
  function resume() {
    if (active) render(moving);
  }
  function visibility() { if (doc.hidden) suspend(); else resume(); }
  controls.addEventListener("start", start);
  controls.addEventListener("end", end);
  doc.addEventListener("visibilitychange", visibility);
  canvas.addEventListener("webglcontextlost", suspend);
  canvas.addEventListener("webglcontextrestored", resume);
  function dispose() {
    disposed = true;
    cancel();
    passes?.dispose();
    controls.removeEventListener("start", start);
    controls.removeEventListener("end", end);
    doc.removeEventListener("visibilitychange", visibility);
    canvas.removeEventListener("webglcontextlost", suspend);
    canvas.removeEventListener("webglcontextrestored", resume);
  }
  return { render, cancel, dispose };
}

// Local mesh construction for the panel. Work in millimetres in the
// instrument's rest frame and return each mesh to its own local basis.
import * as THREE from "three";
const { Vector3, Matrix3, Shape, Path, ExtrudeGeometry } = THREE;
// Through bores share the axes of the two guides and the offset lead screw.
export function fitBushing(part, x, y, z, left, right, length, radius) {
  const body = new Shape();
  const a = -left, b = right, c = 5.8, r = .8;
  body.moveTo(a + r, -c);
  body.lineTo(b - r, -c);
  body.quadraticCurveTo(b, -c, b, -c + r);
  body.lineTo(b, c - r);
  body.quadraticCurveTo(b, c, b - r, c);
  body.lineTo(a + r, c);
  body.quadraticCurveTo(a, c, a, c - r);
  body.lineTo(a, -c + r);
  body.quadraticCurveTo(a, -c, a + r, -c);
  const bore = new Path();
  bore.absarc(0, 0, radius, 0, Math.PI * 2, true);
  body.holes.push(bore);
  part.geometry = new ExtrudeGeometry(body, {
    depth: length - .4, curveSegments: 16, bevelSegments: 2, bevelThickness: .2, bevelSize: .2,
  }).rotateX(-Math.PI / 2).translate(x, y - length / 2 + .2, z).scale(.001, .001, .001)
    .applyMatrix4(part.matrixWorld.clone().invert());
}

// Cut a local relief behind each hinge instead of shifting the full fascia.
// Split long GLB triangles on the boundaries of the relief. Each facet is a
// translation or shear. Even the back ramp preserves positive thickness.
export function cutHingeRelief(part) {
  const { index, attributes: { position, normal } } = part.geometry;
  const inverse = part.matrixWorld.clone().invert();
  const basis = new Matrix3().getNormalMatrix(part.matrixWorld);
  const local = new Matrix3().getNormalMatrix(inverse);
  const points = Array.from({ length: position.count }, (_, i) => {
    const p = new Vector3().fromBufferAttribute(position, i).applyMatrix4(part.matrixWorld).multiplyScalar(1000);
    p.n = new Vector3().fromBufferAttribute(normal, i).applyNormalMatrix(basis);
    return p;
  });
  const out = [], normals = [];
  function split(poly, plane) {
    const lo = [], hi = [];
    let a = poly.at(-1), u = plane(a);
    for (const b of poly) {
      const v = plane(b);
      if (u * v < 0) {
        const x = a.clone().lerp(b, u / (u - v));
        x.n = a.n.clone().lerp(b.n, u / (u - v));
        lo.push(x);
        hi.push(x);
      }
      if (v <= 0)
        lo.push(b);
      if (v >= 0)
        hi.push(b);
      a = b;
      u = v;
    }
    return [lo, hi];
  }
  function emit(poly, depth) {
    if (poly.length < 3) return;
    const base = depth(new Vector3());
    const dx = depth(new Vector3(1, 0, 0)) - base;
    const dy = depth(new Vector3(0, 1, 0)) - base;
    const dz = depth(new Vector3(0, 0, 1)) - base;
    for (let j = 2; j < poly.length; j++) {
      const tri = [poly[0], poly[j - 1], poly[j]];
      if (tri.some((p, k) => p.distanceToSquared(tri[(k + 1) % 3]) < 1e-10)) continue;
      for (const p of tri) {
        const q = p.clone();
        q.z -= depth(p);
        q.multiplyScalar(.001).applyMatrix4(inverse).toArray(out, out.length);
        const nz = p.n.z / (1 - dz);
        new Vector3(p.n.x + dx * nz, p.n.y + dy * nz, nz).applyNormalMatrix(local).toArray(normals, normals.length);
      }
    }
  }
  function pocket(poly, left, right) {
    const flat = () => 0;
    const planes = [p => (p.x - left + 3) * 10, p => (right + 3 - p.x) * 10,
      p => (p.y - 403.5) * 3.5, p => (p.z - 38) * .48];
    let inside = poly;
    for (const plane of planes) {
      const [outside, rest] = split(inside, plane);
      emit(outside, flat);
      if (rest.length < 3) return;
      inside = rest;
    }
    // Choose the shallowest ramp at each point.
    const depths = [...planes, () => 29];
    for (const depth of depths) {
      let face = inside;
      for (const other of depths) {
        if (depth !== other)
          face = split(face, p => depth(p) - other(p))[0];
        if (face.length < 3) break;
      }
      emit(face, depth);
    }
  }
  const at = i => points[index ? index.getX(i) : i];
  for (let i = 0; i < (index?.count ?? position.count); i += 3) {
    const tri = [at(i), at(i + 1), at(i + 2)];
    if (tri.every(p => p.y <= 403.5) || tri.every(p => p.z <= 38)) {
      emit(tri, () => 0);
    } else {
      const [left, right] = split(tri, p => p.x - 114);
      if (left.length >= 3)
        pocket(left, 5, 22);
      if (right.length >= 3)
        pocket(right, 207, 223);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(out, 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  part.geometry = geometry;
}

// 两种原铰链为实心圆柱和整幅叶片，轴销直接穿过实体。保留轴销及所有
// 节点，在同一材质网格内按原轴心重建交错的三节定页、两节动页和通孔。
export function rebuildHinges(n, g, moving, centers) {
  const map = [], positions = [], normals = [], indices = [];
  const { position, normal } = g.attributes, point = new THREE.Vector3();
  for (let i = 0; i < position.count; i++) {
    point.fromBufferAttribute(position, i).applyMatrix4(n.matrixWorld).multiplyScalar(1000);
    if (centers.some(([x, y, z, w]) => Math.abs(point.x - x) < w / 2 + 1 &&
      Math.abs(point.y - y) < 21 && Math.abs(point.z - z) < 25))
      continue;
    map[i] = positions.length / 3;
    positions.push(position.getX(i), position.getY(i), position.getZ(i));
    normals.push(normal.getX(i), normal.getY(i), normal.getZ(i));
  }
  for (let i = 0; i < g.index.count; i += 3) {
    const a = map[g.index.getX(i)], b = map[g.index.getX(i + 1)], c = map[g.index.getX(i + 2)];
    if (a === undefined && b === undefined && c === undefined) continue;
    if (a === undefined || b === undefined || c === undefined)
      throw Error("Hinge crosses mesh boundary");
    indices.push(a, b, c);
  }
  const inv = n.matrixWorld.clone().invert();
  function add(geo) {
    geo.scale(.001, .001, .001).applyMatrix4(inv);
    const offset = positions.length / 3;
    positions.push(...geo.attributes.position.array);
    normals.push(...geo.attributes.normal.array);
    for (const j of geo.index.array)
      indices.push(j + offset);
  }
  for (const [x, y, z, width, r, bore, depth] of centers) {
    const vertical = !moving && width === 88;
    const part = (xc, w, start, end) => {
      const t = width === 88 ? 3.5 : 4;
      const offset = (moving ? 1 : -1) * (start + end) / 2;
      add(new THREE.BoxGeometry(w, vertical ? end - start : t, vertical ? t : end - start)
        .translate(xc, y + (vertical ? offset : 0), z + (vertical ? 0 : offset)));
    };
    part(x, width, r + .4, moving && width === 88 ? 15 : depth);
    for (let j = moving ? 1 : 0; j < 5; j += 2) {
      const xc = x + (j - 2) * width / 5, w = width / 5 - .6;
      const profile = [[r, -w / 2], [r, w / 2], [bore, w / 2], [bore, -w / 2], [r, -w / 2]];
      add(new THREE.LatheGeometry(profile.map(([a, b]) => new THREE.Vector2(a, b)), 64)
        .rotateZ(-Math.PI / 2).translate(xc, y, z));
      part(xc, w, bore + .2, r + 1);
    }
  }
  g.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  g.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
  g.setIndex(indices);
}

// Universal actuator mechanical replay contract (zero-dependency pure ESM).
// Aligned 1:1 with labdojo/tools/mechanical_replay_contract.py for both browser
// and Node.js runtimes without any Three.js dependency.

export const MECHANICAL_SCHEMA_VERSION = 1;

export const EVENT_KINDS = Object.freeze(["mechanism_state", "arm_pick_place", "mover_leg"]);
export const MECHANISM_STATES = Object.freeze(["idle", "accessing", "processing", "fault_locked"]);
export const ENDPOINT_KINDS = Object.freeze(["dock", "station", "rack", "deck_seat"]);
export const ARM_DIRECTIONS = Object.freeze(["load", "unload", "station_to_station"]);

export const FORBIDDEN_S2_KEYS = Object.freeze([
  "temperature_offset_c",
  "waste_ul",
  "waste_dye_nmol",
  "waste_components",
  "hidden_state",
  "actual_stock_ul",
  "actual_stock_volumes",
  "fault_on_read",
  "true_volume_ul",
  "true_concentration_mg_l",
  "delivered_ul",
]);

export const FORBIDDEN_S2_KEY_PREFIXES = Object.freeze([
  "true_",
  "hidden_",
  "quirk",
  "secret",
  "oracle_",
]);

export const FORBIDDEN_HOST_PATHS = Object.freeze(["/Users/", "/home/"]);
export const FORBIDDEN_INTERNAL_REFS = Object.freeze([
  "docs/worklogs/",
  "docs/reviews/",
  "WORKLOG.md",
  "AGENTS.md",
  "virtual_lab/",
]);

export const TILE_ORTHOGONAL_TOL_M = 1e-4;
export const GATED_OPEN_THRESHOLD = 0.99;

const FORBIDDEN_S2_KEY_SET = new Set(FORBIDDEN_S2_KEYS.map((k) => k.toLowerCase()));
const FORBIDDEN_S2_VALUE_TOKEN_RE = /(?:^|[^A-Za-z0-9_])(?:true_|hidden_|quirk|secret|oracle_)/i;
const FORBIDDEN_S2_EXACT_VALUE_RE = new RegExp(
  "(?:^|[^A-Za-z0-9_])(?:" + FORBIDDEN_S2_KEYS.map(escapeRegex).join("|") + ")(?:$|[^A-Za-z0-9_])",
  "i",
);
const FORBIDDEN_WORD_RE = new RegExp("\\b" + "take" + "aways?\\b", "i");

function escapeRegex(text) {
  return String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function clamp01(value) {
  if (value <= 0.0) return 0.0;
  if (value >= 1.0) return 1.0;
  return Number(value);
}

export function smoothstep(u) {
  const x = clamp01(u);
  return x * x * (3.0 - 2.0 * x);
}

function requireNonEmptyStr(value, path) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new Error(`${path} must be a non-empty string`);
  }
  return value;
}

function requireOptionalStr(value, path) {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new Error(`${path} must be a non-empty string or null`);
  }
  return value;
}

function requireBool(value, path) {
  if (typeof value !== "boolean") {
    throw new Error(`${path} must be a boolean`);
  }
  return value;
}

function requireFiniteFloat(value, path) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new Error(`${path} must be a finite number`);
  }
  return value;
}

function requireOptionalFiniteFloat(value, path) {
  if (value === null || value === undefined) {
    return null;
  }
  return requireFiniteFloat(value, path);
}

function endpointMount(endpoint) {
  return `${endpoint.kind}:${endpoint.id}`;
}

function checkS2Clean(value, path = "events") {
  if (isPlainObject(value)) {
    for (const [rawKey, item] of Object.entries(value)) {
      const low = rawKey.toLowerCase();
      if (FORBIDDEN_S2_KEY_SET.has(low)) {
        throw new Error(`${path}.${rawKey}: forbidden S2 key '${rawKey}'`);
      }
      for (const prefix of FORBIDDEN_S2_KEY_PREFIXES) {
        if (low.startsWith(prefix)) {
          throw new Error(`${path}.${rawKey}: forbidden S2 key prefix '${prefix}' on '${rawKey}'`);
        }
      }
      checkS2Clean(item, `${path}.${rawKey}`);
    }
  } else if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      checkS2Clean(value[i], `${path}[${i}]`);
    }
  } else if (typeof value === "string") {
    if (FORBIDDEN_S2_EXACT_VALUE_RE.test(value)) {
      throw new Error(`${path}: forbidden S2 identifier in string value '${value}'`);
    }
    if (FORBIDDEN_S2_VALUE_TOKEN_RE.test(value)) {
      throw new Error(`${path}: forbidden S2 prefix token in string value '${value}'`);
    }
    for (const hostPath of FORBIDDEN_HOST_PATHS) {
      if (value.includes(hostPath)) {
        throw new Error(`${path}: forbidden host path '${hostPath}' in string value`);
      }
    }
    for (const ref of FORBIDDEN_INTERNAL_REFS) {
      if (value.includes(ref)) {
        throw new Error(`${path}: forbidden internal reference '${ref}' in string value`);
      }
    }
    if (FORBIDDEN_WORD_RE.test(value)) {
      throw new Error(`${path}: forbidden word in string value '${value}'`);
    }
  }
}

function parseEndpoint(raw, path) {
  if (!isPlainObject(raw)) {
    throw new Error(`${path} must be an object`);
  }
  const kind = requireNonEmptyStr(raw.kind, `${path}.kind`);
  if (!ENDPOINT_KINDS.includes(kind)) {
    throw new Error(`${path}.kind must be one of ${ENDPOINT_KINDS.join(", ")}, got '${kind}'`);
  }
  const id = requireNonEmptyStr(raw.id, `${path}.id`);
  const seat = requireOptionalStr(raw.seat, `${path}.seat`);
  const out = { kind, id, seat };
  if (raw.asset !== null && raw.asset !== undefined) {
    out.asset = requireNonEmptyStr(raw.asset, `${path}.asset`);
  }
  return out;
}

function normalizeEvent(raw, index, tol = 1e-6) {
  const path = `events[${index}]`;
  if (!isPlainObject(raw)) {
    throw new Error(`${path} must be an object`);
  }
  checkS2Clean(raw, path);

  const kind = requireNonEmptyStr(raw.kind, `${path}.kind`);
  if (!EVENT_KINDS.includes(kind)) {
    throw new Error(`${path}.kind must be one of ${EVENT_KINDS.join(", ")}, got '${kind}'`);
  }

  const tStartS = requireFiniteFloat(raw.t_start_s, `${path}.t_start_s`);
  const tEndS = requireFiniteFloat(raw.t_end_s, `${path}.t_end_s`);
  if (tEndS <= tStartS + tol) {
    throw new Error(`${path}: t_end_s (${tEndS}) must be strictly greater than t_start_s (${tStartS})`);
  }

  if (kind === "mechanism_state") {
    const device = requireNonEmptyStr(raw.device, `${path}.device`);
    const asset = requireNonEmptyStr(raw.asset, `${path}.asset`);
    const seat = requireOptionalStr(raw.seat, `${path}.seat`);
    const state = requireNonEmptyStr(raw.state, `${path}.state`);
    if (!MECHANISM_STATES.includes(state)) {
      throw new Error(`${path}.state must be one of ${MECHANISM_STATES.join(", ")}, got '${state}'`);
    }
    let fromOpen = requireFiniteFloat(raw.from_open, `${path}.from_open`);
    let targetOpen = requireFiniteFloat(raw.target_open, `${path}.target_open`);
    if (fromOpen < 0.0 - tol || fromOpen > 1.0 + tol) {
      throw new Error(`${path}.from_open (${fromOpen}) must be in [0.0, 1.0]`);
    }
    if (targetOpen < 0.0 - tol || targetOpen > 1.0 + tol) {
      throw new Error(`${path}.target_open (${targetOpen}) must be in [0.0, 1.0]`);
    }
    fromOpen = clamp01(fromOpen);
    targetOpen = clamp01(targetOpen);
    const phaseTag = requireOptionalStr(raw.phase_tag, `${path}.phase_tag`);
    const processAction = requireOptionalStr(raw.process_action, `${path}.process_action`);
    const faultCode = requireOptionalStr(raw.fault_code, `${path}.fault_code`);
    const faultLocked = requireBool(raw.fault_locked, `${path}.fault_locked`);
    const carrierId = requireOptionalStr(raw.carrier_id, `${path}.carrier_id`);
    const carrierMounted = requireBool(raw.carrier_mounted, `${path}.carrier_mounted`);

    if (faultLocked) {
      if (state !== "fault_locked") {
        throw new Error(`${path}: fault_locked=true requires state='fault_locked', got '${state}'`);
      }
      if (Math.abs(fromOpen) > tol || Math.abs(targetOpen) > tol) {
        throw new Error(
          `${path}: fault_locked=true requires from_open==0.0 and target_open==0.0, ` +
            `got from_open=${fromOpen}, target_open=${targetOpen}`,
        );
      }
    } else if (state === "fault_locked") {
      throw new Error(`${path}: state='fault_locked' requires fault_locked=true`);
    }

    if (carrierMounted && carrierId === null) {
      throw new Error(`${path}: carrier_mounted=true requires non-empty carrier_id`);
    }
    if (!carrierMounted && carrierId !== null) {
      throw new Error(`${path}: carrier_mounted=false requires carrier_id=null`);
    }

    return {
      kind: "mechanism_state",
      device,
      asset,
      seat,
      state,
      from_open: fromOpen,
      target_open: targetOpen,
      phase_tag: phaseTag,
      process_action: processAction,
      fault_code: faultCode,
      fault_locked: faultLocked,
      carrier_id: carrierId,
      carrier_mounted: carrierMounted,
      t_start_s: tStartS,
      t_end_s: tEndS,
      _index: index,
    };
  }

  if (kind === "arm_pick_place") {
    const armId = requireNonEmptyStr(raw.arm_id, `${path}.arm_id`);
    const armAsset = requireNonEmptyStr(raw.arm_asset, `${path}.arm_asset`);
    const island = requireOptionalStr(raw.island, `${path}.island`);
    const carrierId = requireNonEmptyStr(raw.carrier_id, `${path}.carrier_id`);
    const source = parseEndpoint(raw.source, `${path}.source`);
    const target = parseEndpoint(raw.target, `${path}.target`);
    const direction = requireNonEmptyStr(raw.direction, `${path}.direction`);
    if (!ARM_DIRECTIONS.includes(direction)) {
      throw new Error(`${path}.direction must be one of ${ARM_DIRECTIONS.join(", ")}, got '${direction}'`);
    }
    const graspFrac = requireFiniteFloat(raw.grasp_frac, `${path}.grasp_frac`);
    const releaseFrac = requireFiniteFloat(raw.release_frac, `${path}.release_frac`);
    if (!(0.0 <= graspFrac && graspFrac < releaseFrac && releaseFrac <= 1.0)) {
      throw new Error(
        `${path}: require 0.0 <= grasp_frac < release_frac <= 1.0, ` +
          `got grasp_frac=${graspFrac}, release_frac=${releaseFrac}`,
      );
    }
    const trajectoryRef = requireNonEmptyStr(raw.trajectory_ref, `${path}.trajectory_ref`);
    const railUSrc = requireOptionalFiniteFloat(raw.rail_u_src, `${path}.rail_u_src`);
    const railUDst = requireOptionalFiniteFloat(raw.rail_u_dst, `${path}.rail_u_dst`);
    const deckSeatId = requireOptionalStr(raw.deck_seat_id, `${path}.deck_seat_id`);
    return {
      kind: "arm_pick_place",
      arm_id: armId,
      arm_asset: armAsset,
      island,
      carrier_id: carrierId,
      source,
      target,
      direction,
      grasp_frac: graspFrac,
      release_frac: releaseFrac,
      trajectory_ref: trajectoryRef,
      rail_u_src: railUSrc,
      rail_u_dst: railUDst,
      deck_seat_id: deckSeatId,
      t_start_s: tStartS,
      t_end_s: tEndS,
      _index: index,
    };
  }

  // mover_leg
  const carrierId = requireNonEmptyStr(raw.carrier_id, `${path}.carrier_id`);
  const moverId = requireNonEmptyStr(raw.mover_id, `${path}.mover_id`);
  const srcDock = requireNonEmptyStr(raw.src_dock, `${path}.src_dock`);
  const dstDock = requireNonEmptyStr(raw.dst_dock, `${path}.dst_dock`);
  if (!Array.isArray(raw.tiles) || raw.tiles.length < 2) {
    throw new Error(`${path}.tiles must be an array of at least 2 tile IDs`);
  }
  const tiles = raw.tiles.map((tile, i) => requireNonEmptyStr(tile, `${path}.tiles[${i}]`));
  return {
    kind: "mover_leg",
    carrier_id: carrierId,
    mover_id: moverId,
    src_dock: srcDock,
    dst_dock: dstDock,
    tiles,
    t_start_s: tStartS,
    t_end_s: tEndS,
    _index: index,
  };
}

function compareEvents(a, b) {
  if (a.t_start_s !== b.t_start_s) return a.t_start_s - b.t_start_s;
  if (a.t_end_s !== b.t_end_s) return a.t_end_s - b.t_end_s;
  return a._index - b._index;
}

function intervalsOverlap(aStart, aEnd, bStart, bEnd, tol) {
  return aStart < bEnd - tol && bStart < aEnd - tol;
}

function checkNonOverlapping(items, label, tol) {
  const ordered = [...items].sort(compareEvents);
  for (let i = 0; i < ordered.length - 1; i += 1) {
    const prevEv = ordered[i];
    const nextEv = ordered[i + 1];
    if (intervalsOverlap(prevEv.t_start_s, prevEv.t_end_s, nextEv.t_start_s, nextEv.t_end_s, tol)) {
      throw new Error(
        `Overlapping ${label} events: [${prevEv.t_start_s}, ${prevEv.t_end_s}] ` +
          `and [${nextEv.t_start_s}, ${nextEv.t_end_s}]`,
      );
    }
  }
}

function evalDeviceRaw(devEvents, tS, initOpen) {
  const state = {
    open: clamp01(initOpen),
    state: "idle",
    process_action: null,
    fault_locked: false,
    fault_code: null,
    carrier_id: null,
    carrier_mounted: false,
  };
  for (const ev of devEvents) {
    if (tS < ev.t_start_s) {
      break;
    }
    if (tS < ev.t_end_s) {
      const rawU = (tS - ev.t_start_s) / (ev.t_end_s - ev.t_start_s);
      const s = smoothstep(rawU);
      state.open = ev.from_open + (ev.target_open - ev.from_open) * s;
      state.state = ev.state;
      state.process_action = ev.process_action;
      state.fault_locked = ev.fault_locked;
      state.fault_code = ev.fault_code;
      state.carrier_id = ev.carrier_id;
      state.carrier_mounted = ev.carrier_mounted;
      return state;
    }
    state.open = ev.target_open;
    state.fault_locked = ev.fault_locked;
    state.fault_code = ev.fault_code;
    state.carrier_id = ev.carrier_id;
    state.carrier_mounted = ev.carrier_mounted;
    state.process_action = null;
    state.state = ev.fault_locked ? "fault_locked" : "idle";
  }
  return state;
}

function inferInitialMounts(normalized, initialMounts) {
  const mounts = {};
  if (initialMounts !== null && initialMounts !== undefined) {
    for (const [cid, parent] of Object.entries(initialMounts)) {
      mounts[requireNonEmptyStr(cid, "initial_mounts key")] = requireNonEmptyStr(
        parent,
        `initial_mounts['${cid}']`,
      );
    }
  }
  const ordered = [...normalized].sort(compareEvents);
  for (const ev of ordered) {
    if (ev.kind === "arm_pick_place") {
      if (!(ev.carrier_id in mounts)) {
        mounts[ev.carrier_id] = endpointMount(ev.source);
      }
    } else if (ev.kind === "mover_leg") {
      if (!(ev.carrier_id in mounts)) {
        mounts[ev.carrier_id] = `dock:${ev.src_dock}`;
      }
    } else if (ev.kind === "mechanism_state" && ev.carrier_mounted && ev.carrier_id !== null) {
      if (!(ev.carrier_id in mounts)) {
        mounts[ev.carrier_id] = `station:${ev.device}`;
      }
    }
  }
  return mounts;
}

function buildCarrierTransitions(normalized) {
  const transitions = [];
  for (const ev of normalized) {
    const idx = ev._index;
    if (ev.kind === "arm_pick_place") {
      const dur = ev.t_end_s - ev.t_start_s;
      const tGrasp = ev.t_start_s + ev.grasp_frac * dur;
      const tRelease = ev.t_start_s + ev.release_frac * dur;
      const srcMount = endpointMount(ev.source);
      const dstMount = endpointMount(ev.target);
      const tcpMount = `arm_tcp:${ev.arm_id}`;
      transitions.push([tGrasp, 1, idx, ev.carrier_id, srcMount, tcpMount, `arm_pick_place[${idx}] grasp`]);
      transitions.push([tRelease, 0, idx, ev.carrier_id, tcpMount, dstMount, `arm_pick_place[${idx}] release`]);
    } else if (ev.kind === "mover_leg") {
      const srcMount = `dock:${ev.src_dock}`;
      const moverMount = `mover:${ev.mover_id}`;
      const dstMount = `dock:${ev.dst_dock}`;
      transitions.push([ev.t_start_s, 1, idx, ev.carrier_id, srcMount, moverMount, `mover_leg[${idx}] depart`]);
      transitions.push([ev.t_end_s, 0, idx, ev.carrier_id, moverMount, dstMount, `mover_leg[${idx}] arrive`]);
    }
  }
  transitions.sort((a, b) => {
    if (a[0] !== b[0]) return a[0] - b[0];
    if (a[1] !== b[1]) return a[1] - b[1];
    return a[2] - b[2];
  });
  return transitions;
}

function evalMountsAt(baseMounts, transitions, tS) {
  const mounts = { ...baseMounts };
  for (const [tEv, _phase, _idx, cid, _expected, nextParent] of transitions) {
    if (tEv <= tS) {
      mounts[cid] = nextParent;
    } else {
      break;
    }
  }
  return mounts;
}

function checkTileOrthogonality(ev, tileCoords, pitchM) {
  const coords = [];
  for (const tileId of ev.tiles) {
    if (!(tileId in tileCoords)) {
      throw new Error(`mover_leg[${ev._index}]: unknown tile '${tileId}' not in tile_coords`);
    }
    const rawPt = tileCoords[tileId];
    if (!Array.isArray(rawPt) || (rawPt.length !== 2 && rawPt.length !== 3)) {
      throw new Error(`tile_coords['${tileId}'] must be a 2D or 3D numeric coordinate`);
    }
    const pt = rawPt.map((v, j) => requireFiniteFloat(v, `tile_coords['${tileId}'][${j}]`));
    coords.push(pt);
  }

  for (let i = 0; i < coords.length - 1; i += 1) {
    const p0 = coords[i];
    const p1 = coords[i + 1];
    if (p0.length !== p1.length) {
      throw new Error(
        `mover_leg[${ev._index}]: inconsistent coordinate dimensionality between ` +
          `'${ev.tiles[i]}' and '${ev.tiles[i + 1]}'`,
      );
    }
    const diffs = p0.map((a, axis) => Math.abs(p1[axis] - a));
    const pitchAxes = diffs.filter((d) => Math.abs(d - pitchM) <= TILE_ORTHOGONAL_TOL_M);
    const zeroAxes = diffs.filter((d) => d <= TILE_ORTHOGONAL_TOL_M);
    if (pitchAxes.length !== 1 || zeroAxes.length !== diffs.length - 1) {
      throw new Error(
        `mover_leg[${ev._index}]: non-orthogonal or non-unit-pitch step from ` +
          `'${ev.tiles[i]}' [${p0.join(", ")}] to '${ev.tiles[i + 1]}' [${p1.join(", ")}] ` +
          `(expected single-axis step ${pitchM} m +/- ${TILE_ORTHOGONAL_TOL_M} m, diffs=[${diffs.join(", ")}])`,
      );
    }
  }
}

function sortStrings(iterable) {
  return [...iterable].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
}

export function validateMechanicalEvents(events, options = {}) {
  const stepStart = requireFiniteFloat(
    options.step_start_s ?? options.stepStartS,
    "step_start_s",
  );
  const stepEnd = requireFiniteFloat(
    options.step_end_s ?? options.stepEndS,
    "step_end_s",
  );
  const pitchM = requireFiniteFloat(options.pitch_m ?? options.pitchM ?? 0.24, "pitch_m");
  const tol = requireFiniteFloat(options.tol ?? 1e-6, "tol");
  const gatedRaw = options.gated_assets ?? options.gatedAssets ?? [];
  const initialMounts = options.initial_mounts ?? options.initialMounts ?? null;
  const initialOpen = options.initial_open ?? options.initialOpen ?? null;
  const tileCoords = options.tile_coords ?? options.tileCoords ?? null;
  const deviceAssetsOpt = options.device_assets ?? options.deviceAssets ?? null;

  if (stepEnd <= stepStart + tol) {
    throw new Error(`step_end_s (${stepEnd}) must be greater than step_start_s (${stepStart})`);
  }
  if (pitchM <= 0.0) {
    throw new Error(`pitch_m (${pitchM}) must be positive`);
  }
  if (tol < 0.0) {
    throw new Error(`tol (${tol}) must be non-negative`);
  }
  if (!Array.isArray(events)) {
    throw new Error("events must be an array");
  }

  const gatedSet = new Set();
  for (const item of gatedRaw) {
    gatedSet.add(requireNonEmptyStr(item, "gated_assets item"));
  }

  const initOpenMap = {};
  if (initialOpen !== null && initialOpen !== undefined) {
    for (const [dev, val] of Object.entries(initialOpen)) {
      const dkey = requireNonEmptyStr(dev, "initial_open key");
      const fval = requireFiniteFloat(val, `initial_open['${dkey}']`);
      if (fval < 0.0 - tol || fval > 1.0 + tol) {
        throw new Error(`initial_open['${dkey}'] (${fval}) must be in [0.0, 1.0]`);
      }
      initOpenMap[dkey] = clamp01(fval);
    }
  }

  const devAssetMap = {};
  if (deviceAssetsOpt !== null && deviceAssetsOpt !== undefined) {
    for (const [dev, asset] of Object.entries(deviceAssetsOpt)) {
      devAssetMap[requireNonEmptyStr(dev, "device_assets key")] = requireNonEmptyStr(
        asset,
        `device_assets['${dev}']`,
      );
    }
  }

  const normalized = [];
  const byDevice = new Map();
  const byArm = new Map();
  const byMover = new Map();
  const byCarrierTransport = new Map();
  const byCarrierMounted = new Map();
  const counts = { mechanism_state: 0, arm_pick_place: 0, mover_leg: 0 };

  const pushMap = (map, key, ev) => {
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(ev);
  };

  for (let i = 0; i < events.length; i += 1) {
    const ev = normalizeEvent(events[i], i, tol);
    if (ev.t_start_s < stepStart - tol || ev.t_end_s > stepEnd + tol) {
      throw new Error(
        `events[${i}] (${ev.kind}): time interval [${ev.t_start_s}, ${ev.t_end_s}] ` +
          `exceeds step bounds [${stepStart}, ${stepEnd}]`,
      );
    }
    normalized.push(ev);
    counts[ev.kind] += 1;

    if (ev.kind === "mechanism_state") {
      if (ev.device in devAssetMap && devAssetMap[ev.device] !== ev.asset) {
        throw new Error(
          `events[${i}]: device '${ev.device}' declared conflicting assets ` +
            `'${devAssetMap[ev.device]}' vs '${ev.asset}'`,
        );
      }
      devAssetMap[ev.device] = ev.asset;
      pushMap(byDevice, ev.device, ev);
      if (ev.carrier_mounted && ev.carrier_id !== null) {
        pushMap(byCarrierMounted, ev.carrier_id, ev);
      }
    } else if (ev.kind === "arm_pick_place") {
      pushMap(byArm, ev.arm_id, ev);
      pushMap(byCarrierTransport, ev.carrier_id, ev);
      for (const ep of [ev.source, ev.target]) {
        if (ep.kind === "station" && ep.asset && !(ep.id in devAssetMap)) {
          devAssetMap[ep.id] = ep.asset;
        }
      }
    } else if (ev.kind === "mover_leg") {
      pushMap(byMover, ev.mover_id, ev);
      pushMap(byCarrierTransport, ev.carrier_id, ev);
      if (tileCoords !== null && tileCoords !== undefined) {
        checkTileOrthogonality(ev, tileCoords, pitchM);
      }
    }
  }

  for (const [dev, devEvs] of byDevice.entries()) {
    devEvs.sort(compareEvents);
    checkNonOverlapping(devEvs, `device '${dev}'`, tol);
  }
  for (const [armId, armEvs] of byArm.entries()) {
    armEvs.sort(compareEvents);
    checkNonOverlapping(armEvs, `arm '${armId}'`, tol);
  }
  for (const [moverId, movEvs] of byMover.entries()) {
    movEvs.sort(compareEvents);
    checkNonOverlapping(movEvs, `mover '${moverId}'`, tol);
  }
  for (const [cid, transEvs] of byCarrierTransport.entries()) {
    checkNonOverlapping(transEvs, `carrier '${cid}' transport`, tol);
  }

  for (const [cid, mEvs] of byCarrierMounted.entries()) {
    const orderedM = [...mEvs].sort(compareEvents);
    for (let i = 0; i < orderedM.length; i += 1) {
      for (let j = i + 1; j < orderedM.length; j += 1) {
        const a = orderedM[i];
        const b = orderedM[j];
        if (
          a.device !== b.device &&
          intervalsOverlap(a.t_start_s, a.t_end_s, b.t_start_s, b.t_end_s, tol)
        ) {
          throw new Error(
            `Carrier double ownership: '${cid}' claimed mounted simultaneously by ` +
              `station:${a.device} [${a.t_start_s}, ${a.t_end_s}] and ` +
              `station:${b.device} [${b.t_start_s}, ${b.t_end_s}]`,
          );
        }
      }
    }
  }

  for (const armEvs of byArm.values()) {
    for (const ev of armEvs) {
      const dur = ev.t_end_s - ev.t_start_s;
      const tGrasp = ev.t_start_s + ev.grasp_frac * dur;
      const tRelease = ev.t_start_s + ev.release_frac * dur;
      for (const [label, ep, tCheck] of [
        ["grasp", ev.source, tGrasp],
        ["release", ev.target, tRelease],
      ]) {
        if (ep.kind !== "station") continue;
        const dev = ep.id;
        const asset = devAssetMap[dev] ?? ep.asset ?? null;
        const devEvs = byDevice.get(dev) ?? [];
        const dstate = evalDeviceRaw(devEvs, tCheck, initOpenMap[dev] ?? 0.0);
        if (dstate.fault_locked) {
          throw new Error(
            `arm_pick_place[${ev._index}] (${ev.arm_id} ${label} at t=${tCheck.toFixed(4)}s): ` +
              `station '${dev}' is fault_locked (${dstate.fault_code})`,
          );
        }
        if (dstate.state === "processing") {
          throw new Error(
            `arm_pick_place[${ev._index}] (${ev.arm_id} ${label} at t=${tCheck.toFixed(4)}s): ` +
              `station '${dev}' is currently processing (${dstate.process_action})`,
          );
        }
        const isGated = gatedSet.has(dev) || (asset !== null && gatedSet.has(asset));
        if (isGated && dstate.open < GATED_OPEN_THRESHOLD - tol) {
          throw new Error(
            `arm_pick_place[${ev._index}] (${ev.arm_id} ${label} at t=${tCheck.toFixed(4)}s): ` +
              `gated station '${dev}' (asset='${asset}') open=${dstate.open.toFixed(4)} < ${GATED_OPEN_THRESHOLD}`,
          );
        }
      }
    }
  }

  const baseMounts = inferInitialMounts(normalized, initialMounts);
  const transitions = buildCarrierTransitions(normalized);
  const liveMounts = { ...baseMounts };
  for (const [tEv, _phase, _idx, cid, expectedParent, nextParent, label] of transitions) {
    const actual = liveMounts[cid];
    if (actual !== expectedParent) {
      throw new Error(
        `Carrier ownership violation at ${label} (t=${tEv.toFixed(4)}s): ` +
          `carrier '${cid}' expected at '${expectedParent}', actual parent is '${actual}'`,
      );
    }
    liveMounts[cid] = nextParent;
  }

  for (const [cid, mEvs] of byCarrierMounted.entries()) {
    for (const ev of mEvs) {
      const expected = `station:${ev.device}`;
      const tMid = 0.5 * (ev.t_start_s + ev.t_end_s);
      const actualMid = evalMountsAt(baseMounts, transitions, tMid)[cid];
      if (actualMid !== expected) {
        throw new Error(
          `Carrier double ownership / mount mismatch in mechanism_state[${ev._index}] ` +
            `(t_mid=${tMid.toFixed(4)}s): station:${ev.device} claims '${cid}' mounted, ` +
            `but actual parent is '${actualMid}'`,
        );
      }
      for (const tev of byCarrierTransport.get(cid) ?? []) {
        if (intervalsOverlap(ev.t_start_s, ev.t_end_s, tev.t_start_s, tev.t_end_s, tol)) {
          throw new Error(
            `Carrier double ownership: '${cid}' claimed mounted on station:${ev.device} ` +
              `[${ev.t_start_s}, ${ev.t_end_s}] while active in ${tev.kind}[${tev._index}] ` +
              `[${tev.t_start_s}, ${tev.t_end_s}]`,
          );
        }
      }
    }
  }

  const allDevices = sortStrings(new Set([...byDevice.keys(), ...Object.keys(initOpenMap)]));
  const allArms = sortStrings(byArm.keys());
  const allMovers = sortStrings(byMover.keys());
  const allCarriers = sortStrings(new Set([...Object.keys(baseMounts), ...Object.keys(liveMounts)]));
  const finalMounts = {};
  for (const cid of sortStrings(Object.keys(liveMounts))) {
    finalMounts[cid] = liveMounts[cid];
  }

  return {
    schema_version: MECHANICAL_SCHEMA_VERSION,
    ok: true,
    event_count: normalized.length,
    counts_by_kind: counts,
    step_start_s: stepStart,
    step_end_s: stepEnd,
    devices: allDevices,
    arms: allArms,
    movers: allMovers,
    carriers: allCarriers,
    final_mounts: finalMounts,
  };
}

export function evaluateMechanicalState(events, tSec, options = {}) {
  const tVal = requireFiniteFloat(tSec, "t_s");
  const initialMounts = options.initial_mounts ?? options.initialMounts ?? null;
  const initialOpen = options.initial_open ?? options.initialOpen ?? null;

  const initOpenMap = {};
  if (initialOpen !== null && initialOpen !== undefined) {
    for (const [dev, val] of Object.entries(initialOpen)) {
      initOpenMap[String(dev)] = clamp01(requireFiniteFloat(val, `initial_open['${dev}']`));
    }
  }

  const normalized = events.map((raw, idx) => normalizeEvent(raw, idx));
  const byDevice = new Map();
  const byArm = new Map();
  const byMover = new Map();
  const pushMap = (map, key, ev) => {
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(ev);
  };

  for (const ev of normalized) {
    if (ev.kind === "mechanism_state") pushMap(byDevice, ev.device, ev);
    else if (ev.kind === "arm_pick_place") pushMap(byArm, ev.arm_id, ev);
    else if (ev.kind === "mover_leg") pushMap(byMover, ev.mover_id, ev);
  }
  for (const lst of byDevice.values()) lst.sort(compareEvents);
  for (const lst of byArm.values()) lst.sort(compareEvents);
  for (const lst of byMover.values()) lst.sort(compareEvents);

  const baseMounts = inferInitialMounts(normalized, initialMounts);
  const transitions = buildCarrierTransitions(normalized);
  const carrierMounts = evalMountsAt(baseMounts, transitions, tVal);
  const sortedCarriers = sortStrings(Object.keys(carrierMounts));

  const devicesOut = {};
  for (const dev of sortStrings(new Set([...byDevice.keys(), ...Object.keys(initOpenMap)]))) {
    const dstate = evalDeviceRaw(byDevice.get(dev) ?? [], tVal, initOpenMap[dev] ?? 0.0);
    const stationTag = `station:${dev}`;
    const mountedCid = dstate.carrier_id;
    if (mountedCid !== null && carrierMounts[mountedCid] === stationTag) {
      dstate.carrier_mounted = true;
    } else {
      const foundCid = sortedCarriers.find((cid) => carrierMounts[cid] === stationTag) ?? null;
      dstate.carrier_id = foundCid;
      dstate.carrier_mounted = foundCid !== null;
    }
    devicesOut[dev] = dstate;
  }

  const armsOut = {};
  for (const armId of sortStrings(byArm.keys())) {
    let activeEv = null;
    for (const ev of byArm.get(armId)) {
      if (ev.t_start_s <= tVal && tVal < ev.t_end_s) {
        activeEv = ev;
        break;
      }
    }
    if (activeEv === null) {
      armsOut[armId] = {
        active: false,
        u: 0.0,
        carrying: false,
        carrier_id: null,
        trajectory_ref: null,
        direction: null,
        source: null,
        target: null,
        rail_u_src: null,
        rail_u_dst: null,
        deck_seat_id: null,
      };
    } else {
      const dur = activeEv.t_end_s - activeEv.t_start_s;
      const u = clamp01((tVal - activeEv.t_start_s) / dur);
      const tGrasp = activeEv.t_start_s + activeEv.grasp_frac * dur;
      const tRelease = activeEv.t_start_s + activeEv.release_frac * dur;
      const carrying = tVal >= tGrasp && tVal < tRelease;
      armsOut[armId] = {
        active: true,
        u,
        carrying,
        carrier_id: activeEv.carrier_id,
        trajectory_ref: activeEv.trajectory_ref,
        direction: activeEv.direction,
        source: {
          kind: activeEv.source.kind,
          id: activeEv.source.id,
          seat: activeEv.source.seat,
        },
        target: {
          kind: activeEv.target.kind,
          id: activeEv.target.id,
          seat: activeEv.target.seat,
        },
        rail_u_src: activeEv.rail_u_src,
        rail_u_dst: activeEv.rail_u_dst,
        deck_seat_id: activeEv.deck_seat_id,
      };
    }
  }

  const moversOut = {};
  for (const moverId of sortStrings(byMover.keys())) {
    let activeEv = null;
    for (const ev of byMover.get(moverId)) {
      if (ev.t_start_s <= tVal && tVal < ev.t_end_s) {
        activeEv = ev;
        break;
      }
    }
    if (activeEv === null) {
      moversOut[moverId] = {
        active: false,
        u: 0.0,
        carrier_id: null,
        src_dock: null,
        dst_dock: null,
        tiles: [],
      };
    } else {
      const dur = activeEv.t_end_s - activeEv.t_start_s;
      const rawU = clamp01((tVal - activeEv.t_start_s) / dur);
      moversOut[moverId] = {
        active: true,
        u: smoothstep(rawU),
        carrier_id: activeEv.carrier_id,
        src_dock: activeEv.src_dock,
        dst_dock: activeEv.dst_dock,
        tiles: [...activeEv.tiles],
      };
    }
  }

  const sortedMountsOut = {};
  for (const cid of sortedCarriers) {
    sortedMountsOut[cid] = carrierMounts[cid];
  }

  return {
    t_s: tVal,
    devices: devicesOut,
    arms: armsOut,
    movers: moversOut,
    carrier_mounts: sortedMountsOut,
  };
}

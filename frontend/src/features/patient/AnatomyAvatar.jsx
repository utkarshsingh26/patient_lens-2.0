import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ANATOMY_BY_KEY, ATTRIBUTION } from 'open-anatomy-3d';
import {
  AmbientLight, Box3, Color, DirectionalLight,
  PerspectiveCamera, Raycaster, Scene, Vector2, Vector3, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';
import { clusterPainPoints } from './painPoints';
import { patientApi } from '../../auth';

function organPoint(model, key) {
  const organ = model.getObjectByName(key);
  const anchors = organ?.isMesh ? [organ] : ['l', 'r'].map((side) => model.getObjectByName(`${key}_${side}`)).filter(Boolean);
  const bounds = new Box3();
  for (const anchor of anchors) bounds.union(new Box3().setFromObject(anchor));
  if (bounds.isEmpty()) return null;
  return {
    position: bounds.getCenter(new Vector3()).toArray(),
    label: ANATOMY_BY_KEY[key]?.label ?? key.replaceAll('_', ' '),
    unspecified: anchors.length > 1,
  };
}

function disposeModel(model) {
  model?.traverse((node) => {
    if (!node.isMesh) return;
    node.geometry.dispose();
    for (const material of Array.isArray(node.material) ? node.material : [node.material]) {
    }
  });
}

export default function AnatomyAvatar({ sex, findings, findingsStatus, patientId, snapshot }) {
  const host = useRef(null);
  const viewport = useRef(null);
  const view = useRef(null);
  const drag = useRef(null);
  const [status, setStatus] = useState('loading');
  const [manualPoints, setManualPoints] = useState([]);
  const [automaticPoints, setAutomaticPoints] = useState([]);
  const [hiddenPoints, setHiddenPoints] = useState([]);
  const [projected, setProjected] = useState([]);
  const [expanded, setExpanded] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [placement, setPlacement] = useState(null);
  const [dragPreview, setDragPreview] = useState(null);
  const [saveStatus, setSaveStatus] = useState('');
  const closeTimer = useRef(null);
  const modelSex = snapshot ? snapshot.model_key.replace(/^anatomy-/, '') : sex?.toLowerCase();
  const points = useMemo(
    () => snapshot?.points ?? [...automaticPoints.filter(({ id }) => !hiddenPoints.includes(id)), ...manualPoints],
    [snapshot, automaticPoints, hiddenPoints, manualPoints],
  );
  const selected = points.find(({ id }) => id === selectedId);

  useEffect(() => {
    if (!['female', 'male'].includes(modelSex)) return;
    const element = host.current;
    let renderer;
    try {
      renderer = new WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      setStatus('unavailable');
      return;
    }

    setStatus('loading');
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.domElement.setAttribute('aria-label', 'Interactive anatomy model');
    element.appendChild(renderer.domElement);
    const scene = new Scene();
    scene.background = new Color('#eef5fb');
    scene.add(new AmbientLight(0xffffff, 1.7));
    const light = new DirectionalLight(0xffffff, 2);
    light.position.set(2, 3, 4);
    scene.add(light);

    const camera = new PerspectiveCamera(39, 1, 0.01, 30);
    camera.position.set(0, 0.9, 3.2);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.set(0, 0.9, 0);
    controls.enableDamping = true;
    controls.minDistance = 0.35;
    controls.maxDistance = 7;
    let model;
    let cancelled = false;
    const observer = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = element;
      if (!width || !height) return;
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      renderer.setSize(width, height, false);
    });
    observer.observe(element);
    renderer.setAnimationLoop(() => {
      if (!element.clientWidth || !element.clientHeight) return;
      controls.update();
      renderer.render(scene, camera);
    });

    const loader = new GLTFLoader().setMeshoptDecoder(MeshoptDecoder);
    loader.loadAsync(`${import.meta.env.BASE_URL}anatomy/anatomy-${modelSex}.glb`).then(({ scene: anatomy }) => {
      if (cancelled) {
        disposeModel(anatomy);
        return;
      }
      model = anatomy;
      scene.add(model);
      for (const layer of ['muscles', 'skeleton', 'vessels', 'nerves']) {
        const node = model.getObjectByName(layer);
        if (node) node.visible = false;
      }
      model.getObjectByName('skin')?.traverse((node) => {
        if (!node.isMesh) return;
        for (const skin of Array.isArray(node.material) ? node.material : [node.material]) {
          skin.transparent = true;
          skin.opacity = 0.2;
          skin.depthWrite = false;
        }
      });
      const box = new Box3().setFromObject(model);
      box.getCenter(controls.target);
      camera.position.copy(controls.target).add(new Vector3(0, 0, Math.max(2.9, box.getSize(new Vector3()).y * 1.9)));
      controls.update();
      view.current = { model, camera, controls };
      setStatus('ready');
    }).catch(() => { if (!cancelled) setStatus('unavailable'); });

    return () => {
      cancelled = true;
      view.current = null;
      observer.disconnect();
      renderer.setAnimationLoop(null);
      controls.dispose();
      disposeModel(model);
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [modelSex]);

  useEffect(() => {
    if (snapshot || status !== 'ready' || !view.current) return;
    const { model } = view.current;
    setAutomaticPoints(Object.entries(findings ?? {}).flatMap(([key, issue]) => {
      const anchor = organPoint(model, key);
      return anchor ? [{
        id: `report:${key}:${issue}`, ...anchor, anatomy_key: key, source: 'report',
        note: anchor.unspecified ? `${issue} (side unspecified)` : issue,
      }] : [];
    }));
  }, [status, findings, modelSex, snapshot]);

  useEffect(() => {
    if (!view.current || status !== 'ready') return;
    const { camera, controls } = view.current;
    const element = host.current;
    function projectPoints() {
      camera.updateMatrixWorld();
      const next = points.flatMap((point) => {
        const position = dragPreview?.id === point.id ? dragPreview.position : point.position;
        const projectedPoint = new Vector3(...position).project(camera);
        if (Math.abs(projectedPoint.x) > 1 || Math.abs(projectedPoint.y) > 1 || Math.abs(projectedPoint.z) > 1) return [];
        return [{ ...point, x: (projectedPoint.x + 1) * element.clientWidth / 2,
          y: (1 - projectedPoint.y) * element.clientHeight / 2 }];
      });
      setProjected(next);
    }
    const observer = new ResizeObserver(projectPoints);
    observer.observe(element);
    controls.addEventListener('change', projectPoints);
    projectPoints();
    return () => {
      observer.disconnect();
      controls.removeEventListener('change', projectPoints);
    };
  }, [status, points, dragPreview]);

  useEffect(() => () => clearTimeout(closeTimer.current), []);

  function changePoint(point, changes) {
    if (point.id.startsWith('report:')) {
      setHiddenPoints((current) => [...current, point.id]);
      const id = crypto.randomUUID();
      setManualPoints((current) => [...current, { ...point, ...changes, id }]);
      setSelectedId(id);
    } else {
      setManualPoints((current) => current.map((entry) =>
        entry.id === point.id ? { ...entry, ...changes } : entry));
    }
  }

  function surfacePosition(clientX, clientY) {
    if (!view.current) return null;
    const { model, camera } = view.current;
    const skin = model.getObjectByName('skin');
    if (!skin) return null;
    const rect = host.current.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const ray = new Raycaster();
    ray.setFromCamera(new Vector2((clientX - rect.left) / rect.width * 2 - 1,
      1 - (clientY - rect.top) / rect.height * 2), camera);
    return ray.intersectObject(skin, true)[0]?.point.toArray() ?? null;
  }

  function placePoint(event) {
    if (!placement || event.target.tagName !== 'CANVAS') return;
    const position = surfacePosition(event.clientX, event.clientY);
    if (!position) return;
    if (placement === 'move' && selected) {
      changePoint(selected, { position });
    } else if (placement === 'add') {
      const id = crypto.randomUUID();
      setManualPoints((current) => [...current, { id, label: 'Custom point', note: '', position }]);
      setSelectedId(id);
    }
    setPlacement(null);
    setExpanded(null);
  }

  function startDrag(event, point) {
    if (snapshot || event.button !== 0 || !event.isPrimary || placement) return;
    const { left, top } = host.current.getBoundingClientRect();
    drag.current = {
      point, pointerId: event.pointerId, startX: event.clientX, startY: event.clientY,
      offsetX: event.clientX - left - point.x, offsetY: event.clientY - top - point.y,
      position: null,
    };
  }

  function moveDrag(event) {
    const active = drag.current;
    if (!active || event.pointerId !== active.pointerId) return;
    if (!viewport.current.hasPointerCapture(event.pointerId)) {
      if (Math.hypot(event.clientX - active.startX, event.clientY - active.startY) < 4) return;
      viewport.current.setPointerCapture(event.pointerId);
      clearTimeout(closeTimer.current);
      setExpanded(null);
    }
    const position = surfacePosition(event.clientX - active.offsetX, event.clientY - active.offsetY);
    if (!position) return;
    active.position = position;
    setDragPreview({ id: active.point.id, position });
  }

  function finishDrag(event, commit = true) {
    const active = drag.current;
    if (!active || event.pointerId !== active.pointerId) return;
    drag.current = null;
    setDragPreview(null);
    if (commit && active.position) changePoint(active.point, { position: active.position });
  }

  function expand(id) {
    clearTimeout(closeTimer.current);
    setExpanded(id);
  }

  function scheduleCollapse() {
    clearTimeout(closeTimer.current);
    closeTimer.current = setTimeout(() => setExpanded(null), 250);
  }

  async function saveAvatar() {
    setSaveStatus('Saving…');
    try {
      const response = await patientApi(`/api/patients/${patientId}/avatar-snapshots`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model_key: `anatomy-${modelSex}`, model_version: 'v1', points }),
      });
      if (!response.ok) throw new Error();
      setSaveStatus('Snapshot saved.');
    } catch {
      setSaveStatus('Could not save the snapshot. Try again.');
    }
  }

  return (
    <>
      <div className="workspace-avatar-view anatomy-view" ref={viewport}
        onPointerMove={moveDrag} onPointerUp={finishDrag}
        onPointerCancel={(event) => finishDrag(event, false)}
        onLostPointerCapture={(event) => finishDrag(event, false)}
        onPointerLeave={(event) => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId)) finishDrag(event, false);
        }}>
        <div className={`anatomy-canvas${placement ? ' anatomy-canvas--placing' : ''}`} ref={host} onClick={placePoint} />
        {!placement && clusterPainPoints(projected).map(({ id, x, y, members }) => {
          const count = members.length;
          const size = Math.min(15 + (count - 1) * 5, 46);
          const show = expanded === id;
          return (
            <div className="anatomy-point-cluster" key={id} style={{ left: x, top: y }}
              onPointerEnter={() => expand(id)} onPointerLeave={scheduleCollapse}>
              <button className="anatomy-point" type="button"
                aria-label={count > 1 ? `${count} overlapping pain points` : members[0].label}
                style={{ width: size, height: size,
                  background: `hsl(0 ${Math.min(70 + count * 5, 100)}% ${Math.max(61 - count * 4, 34)}%)` }}
                onFocus={() => expand(id)} onBlur={scheduleCollapse}
                onPointerDown={count === 1 ? (event) => startDrag(event, members[0]) : undefined}
                onClick={() => count === 1 && !snapshot ? setSelectedId(members[0].id) : expand(id)}>
                {count > 1 ? count : ''}
              </button>
              {show && members.map((point, index) => {
                const angle = count === 1 ? 0 : index * Math.PI * 2 / count - Math.PI / 2;
                const radius = count === 1 ? 14 : 40 + Math.sqrt(count) * 8;
                const dx = Math.cos(angle) * radius;
                const dy = Math.sin(angle) * radius;
                const lineX = dx - point.x + x;
                const lineY = dy - point.y + y;
                return (
                  <React.Fragment key={point.id}>
                    <span className="anatomy-point-line" aria-hidden="true" style={{
                      left: point.x - x, top: point.y - y, width: Math.hypot(lineX, lineY),
                      transform: `rotate(${Math.atan2(lineY, lineX)}rad)`,
                    }} />
                    <button type="button" className="anatomy-point-label"
                      style={{ left: dx, top: dy, transform: `translate(${dx < 0 ? '-100%' : '0'}, -50%)` }}
                      onPointerDown={(event) => startDrag(event, point)}
                      onFocus={() => expand(id)} onClick={snapshot ? undefined : () => setSelectedId(point.id)}>
                      <strong>{point.label}</strong><span>{point.note || 'No note yet'}</span>
                    </button>
                  </React.Fragment>
                );
              })}
            </div>
          );
        })}
        {patientId && !snapshot && (
          <div className="anatomy-save">
            <span role="status">{saveStatus}</span>
            <button type="button" disabled={status !== 'ready' || saveStatus === 'Saving…'} onClick={saveAvatar}>Save</button>
          </div>
        )}
        {status !== 'ready' && (
          <p className="anatomy-status" role="status">
            {status === 'unavailable' ? 'The 3D model is unavailable on this device.' : 'Loading anatomy…'}
          </p>
        )}
      </div>
      {!snapshot && (<>
      <div className="anatomy-point-tools">
        <button type="button" disabled={status !== 'ready'} onClick={() => setPlacement('add')}>Add pain point</button>
        {placement && (
          <><span role="status">Click the body to {placement === 'add' ? 'place' : 'move'} the point.</span>
            <button type="button" onClick={() => setPlacement(null)}>Cancel</button></>
        )}
        {selected && (
          <div className="anatomy-point-editor">
            <strong>{selected.label}</strong>
            <label>Point note
              <textarea rows={2} maxLength={500} value={selected.note}
                onChange={(event) => changePoint(selected, { note: event.target.value })} />
            </label>
            <button type="button" onClick={() => setPlacement('move')}>Move</button>
            <button type="button" onClick={() => {
              if (selected.id.startsWith('report:')) setHiddenPoints((current) => [...current, selected.id]);
              else setManualPoints((current) => current.filter(({ id }) => id !== selected.id));
              setSelectedId(null);
              setPlacement(null);
              setExpanded(null);
            }}>Delete</button>
            <button type="button" onClick={() => { setSelectedId(null); setPlacement(null); }}>Done</button>
          </div>
        )}
      </div>
      {findingsStatus === 'checking' && <p className="anatomy-feedback" role="status">Checking for report findings…</p>}
      {findingsStatus === 'empty' && <p className="anatomy-feedback">No report-supported organ findings to mark.</p>}
      {findingsStatus === 'unavailable' && <p className="anatomy-feedback" role="status">Organ findings are unavailable.</p>}
      {points.length > 0 && (
        <ul className="anatomy-findings" aria-label="Pain points">
          {points.map((point) => (
            <li key={point.id}><button type="button" onClick={() => {
              setSelectedId(point.id);
              setPlacement(null);
            }}>{point.label}{point.note && `: ${point.note}`}</button></li>
          ))}
        </ul>
      )}
      </>)}
      <details className="anatomy-credit">
        <summary>Model credits</summary>
        <p>{ATTRIBUTION} <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a></p>
      </details>
    </>
  );
}

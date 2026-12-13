import React, { useEffect, useRef, useState } from 'react';
import { ANATOMY_BY_KEY, ATTRIBUTION } from 'open-anatomy-3d';
import {
  AmbientLight, Box3, Color, DirectionalLight, Group, Mesh, MeshBasicMaterial,
  PerspectiveCamera, Raycaster, Scene, SphereGeometry, Vector2, Vector3, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';

function disposeModel(model) {
  model?.traverse((node) => {
    if (!node.isMesh) return;
    node.geometry.dispose();
    for (const material of Array.isArray(node.material) ? node.material : [node.material]) {
      material.dispose();
    }
  });
}

export default function AnatomyAvatar({ sex, findings, findingsStatus }) {
  const host = useRef(null);
  const view = useRef(null);
  const [status, setStatus] = useState('loading');
  const [hovered, setHovered] = useState(null);
  const modelSex = sex?.toLowerCase();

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
    const markers = new Group();
    const geometry = new SphereGeometry(0.033, 16, 12);
    const material = new MeshBasicMaterial({ color: '#e31d3d', depthTest: false, depthWrite: false, toneMapped: false });
    scene.add(markers);
    const ray = new Raycaster();
    const pointer = new Vector2();

    function inspectMarker(event) {
      const rect = renderer.domElement.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      pointer.set(x / rect.width * 2 - 1, 1 - y / rect.height * 2);
      ray.setFromCamera(pointer, camera);
      const hit = ray.intersectObjects(markers.children, false)[0]?.object;
      renderer.domElement.style.cursor = hit ? 'help' : '';
      setHovered(hit ? { ...hit.userData, x: Math.min(x + 10, Math.max(8, rect.width - 170)), y } : null);
    }
    function clearMarker() {
      renderer.domElement.style.cursor = '';
      setHovered(null);
    }
    renderer.domElement.addEventListener('pointermove', inspectMarker);
    renderer.domElement.addEventListener('pointerdown', inspectMarker);
    renderer.domElement.addEventListener('pointerleave', clearMarker);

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
      view.current = { model, markers, geometry, material };
      setStatus('ready');
    }).catch(() => { if (!cancelled) setStatus('unavailable'); });

    return () => {
      cancelled = true;
      view.current = null;
      observer.disconnect();
      renderer.domElement.removeEventListener('pointermove', inspectMarker);
      renderer.domElement.removeEventListener('pointerdown', inspectMarker);
      renderer.domElement.removeEventListener('pointerleave', clearMarker);
      renderer.setAnimationLoop(null);
      controls.dispose();
      disposeModel(model);
      geometry.dispose();
      material.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    };
  }, [modelSex]);

  useEffect(() => {
    if (status !== 'ready' || !view.current) return;
    const { model, markers, geometry, material } = view.current;
    markers.clear();
    setHovered(null);
    for (const [key, issue] of Object.entries(findings ?? {})) {
      const organ = model.getObjectByName(key);
      const anchors = (organ?.isMesh ? [organ] : ['l', 'r'].map((side) => model.getObjectByName(`${key}_${side}`)))
        .filter((node) => node?.isMesh);
      if (!anchors.length) continue;
      const bounds = new Box3();
      for (const anchor of anchors) bounds.union(new Box3().setFromObject(anchor));
      if (bounds.isEmpty()) continue;
      const marker = new Mesh(geometry, material);
      bounds.getCenter(marker.position);
      marker.userData = {
        label: ANATOMY_BY_KEY[key]?.label ?? key.replaceAll('_', ' '),
        issue: anchors.length > 1 ? `${issue} (side unspecified)` : issue,
      };
      marker.renderOrder = 10;
      markers.add(marker);
    }
    markers.updateMatrixWorld(true);
  }, [status, findings, modelSex]);

  return (
    <>
      <div className="workspace-avatar-view anatomy-view">
        <div className="anatomy-canvas" ref={host} />
        {hovered && (
          <div className="anatomy-marker-tooltip" role="tooltip"
            style={{ left: hovered.x, top: hovered.y, transform: hovered.y > 100 ? 'translateY(calc(-100% - 8px))' : 'translateY(8px)' }}>
            <strong>{hovered.label}</strong><span>{hovered.issue}</span>
          </div>
        )}
        {status !== 'ready' && (
          <p className="anatomy-status" role="status">
            {status === 'unavailable' ? 'The 3D model is unavailable on this device.' : 'Loading anatomy…'}
          </p>
        )}
      </div>
      {findingsStatus === 'checking' && <p className="anatomy-feedback" role="status">Checking for report findings…</p>}
      {findingsStatus === 'empty' && <p className="anatomy-feedback">No report-supported organ findings to mark.</p>}
      {findingsStatus === 'unavailable' && <p className="anatomy-feedback" role="status">Organ findings are unavailable.</p>}
      {Object.keys(findings ?? {}).length > 0 && (
        <dl className="anatomy-findings" aria-label="Report findings">
          {Object.entries(findings).map(([key, issue]) => (
            <div key={key}><dt>{ANATOMY_BY_KEY[key]?.label ?? key.replaceAll('_', ' ')}</dt><dd>{issue}</dd></div>
          ))}
        </dl>
      )}
      <details className="anatomy-credit">
        <summary>Model credits</summary>
        <p>{ATTRIBUTION} <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a></p>
      </details>
    </>
  );
}
